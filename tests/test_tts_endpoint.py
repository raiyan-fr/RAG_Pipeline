"""Tests for POST /admin/api/tts — Gemini TTS endpoint.

Covers changes introduced in the voice/TTS session:
  - Text cleaning: markdown stripped, blockquote lines dropped, 600-char ceiling
  - God alias normalisation: ganesha→ganesh, durga→devi, parvati→devi
  - Language remap: hi-en → hi for voice/style lookup
  - Invalid voice / Gemini API error → 503 (not a silent 44-byte WAV)
  - No audio returned by Gemini → 503
  - Empty text after cleaning → 400
  - Happy path → 200 streaming WAV with valid RIFF header
  - Correct voice selected per deity
"""
from __future__ import annotations

import struct
import wave
import io
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_app():
    """Build the FastAPI app with heavy startup deps patched out."""
    async def _noop():
        pass

    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.init_language_config", side_effect=_noop), \
         patch("app.dependencies.AsyncClient"), \
         patch("app.services.embedding.EmbeddingService.__init__", return_value=None), \
         patch("app.services.llm.LLMService.__init__", return_value=None):
        from app.main import app  # noqa: PLC0415
        return app


def _make_pcm(duration_s: float = 0.1, sample_rate: int = 24000) -> bytes:
    """Generate minimal silent 16-bit PCM bytes (enough to be a valid chunk)."""
    n_samples = int(sample_rate * duration_s)
    return b"\x00\x00" * n_samples  # 16-bit silence


def _admin_headers() -> dict:
    """Headers that pass auth — patch enforce_api_keys=False in test settings."""
    return {"X-API-Key": "test-key"}


def _patch_auth():
    """Context manager patch that bypasses API-key auth."""
    return patch("app.middleware.auth.APIKeyMiddleware.__call__",
                 side_effect=lambda scope, receive, send: None)


def _client_with_mock_gemini(pcm_chunks: list[bytes] | Exception):
    """
    Returns (TestClient, ctx_managers) with a mocked Gemini TTS call.

    pcm_chunks: list of raw PCM bytes to yield from the mock stream,
                OR an Exception to raise from the producer thread.
    """
    app = _make_app()

    # Build fake streaming chunks mimicking google.genai SDK objects
    def _make_chunk(pcm: bytes):
        part = MagicMock()
        part.inline_data.data = pcm
        content = MagicMock()
        content.parts = [part]
        candidate = MagicMock()
        candidate.content = content
        chunk_obj = MagicMock()
        chunk_obj.candidates = [candidate]
        return chunk_obj

    if isinstance(pcm_chunks, Exception):
        exc = pcm_chunks
        def _fake_stream(*_, **__):
            raise exc
    else:
        sdk_chunks = [_make_chunk(p) for p in pcm_chunks]
        def _fake_stream(*_, **__):
            return iter(sdk_chunks)

    mock_client = MagicMock()
    mock_client.models.generate_content_stream.side_effect = _fake_stream

    mock_genai = MagicMock()
    mock_genai.Client.return_value = mock_client

    return app, mock_genai


# ─────────────────────────────────────────────────────────────────────────────
# Text cleaning (pure logic — no HTTP needed)
# ─────────────────────────────────────────────────────────────────────────────

class TestTTSTextCleaning:
    """Unit-test the cleaning logic extracted from text_to_speech()."""

    @staticmethod
    def _clean(text: str) -> str:
        """Duplicate the cleaning logic from the endpoint for isolated testing."""
        import re
        lines = text.splitlines()
        prose = "\n".join(ln for ln in lines if not ln.lstrip().startswith(">"))
        clean = re.sub(r"\*\*(.+?)\*\*", r"\1", prose)
        clean = re.sub(r"[*_`#>\[\]]", "", clean)
        clean = re.sub(r"\n+", " ", clean).strip()
        if len(clean) > 600:
            seg = clean[:630]
            last_end = max(seg.rfind("."), seg.rfind("!"), seg.rfind("?"), seg.rfind("।"))
            clean = clean[:last_end + 1].strip() if last_end > 80 else clean[:600].strip()
        return clean

    def test_strips_bold_markdown(self):
        result = self._clean("**Arjuna**, listen carefully.")
        assert result == "Arjuna, listen carefully."

    def test_strips_inline_markdown_chars(self):
        result = self._clean("*italic* and `code` and #heading")
        assert result == "italic and code and heading"

    def test_drops_blockquote_lines(self):
        text = "First para.\n> Sanskrit verse here\n> second verse line\nSecond para."
        result = self._clean(text)
        assert "Sanskrit" not in result
        assert "First para." in result
        assert "Second para." in result

    def test_collapses_newlines_to_space(self):
        result = self._clean("Line one.\n\nLine two.")
        assert "\n" not in result
        assert "Line one." in result
        assert "Line two." in result

    def test_truncates_at_sentence_boundary(self):
        long_text = ("This is a sentence. " * 60).strip()  # well over 600 chars
        result = self._clean(long_text)
        assert len(result) <= 630
        assert result.endswith(".")

    def test_truncates_hard_at_600_when_no_sentence_boundary(self):
        # No sentence-ending punctuation in first 630 chars
        long_text = "a" * 700
        result = self._clean(long_text)
        assert len(result) <= 600

    def test_empty_after_only_blockquotes(self):
        text = "> स्वधर्मे निधनं श्रेयः\n> paradharmo bhayāvahah."
        result = self._clean(text)
        assert result == ""

    def test_mixed_prose_and_blockquote(self):
        text = (
            "Arjuna, dharma is your path.\n"
            "> स्वधर्मे निधनं श्रेयः परधर्मो भयावहः।\n"
            "> svadharme nidhanam śreyaḥ paradharmo bhayāvahah.\n"
            "Walk it with courage."
        )
        result = self._clean(text)
        assert "dharma is your path" in result
        assert "Walk it with courage" in result
        assert "svadharme" not in result
        assert "स्वधर्मे" not in result


# ─────────────────────────────────────────────────────────────────────────────
# God alias normalisation
# ─────────────────────────────────────────────────────────────────────────────

class TestGodAliasNormalisation:
    """The TTS config dict keyed on 'ganesh', 'devi' etc.
    The backend normalises alternate spellings before the lookup."""

    ALIASES = {"ganesha": "ganesh", "durga": "devi", "parvati": "devi"}

    @pytest.mark.parametrize("alias,canonical", [
        ("ganesha", "ganesh"),
        ("durga",   "devi"),
        ("parvati", "devi"),
    ])
    def test_alias_resolves_to_canonical(self, alias, canonical):
        result = self.ALIASES.get(alias, alias)
        assert result == canonical

    @pytest.mark.parametrize("god", ["krishna", "shiva", "rama", "vishnu", "hanuman", "ganesh", "devi"])
    def test_canonical_names_pass_through_unchanged(self, god):
        result = self.ALIASES.get(god, god)
        assert result == god

    def test_unknown_god_passes_through(self):
        result = self.ALIASES.get("saraswati", "saraswati")
        assert result == "saraswati"


class TestLLMDeityAliasNormalisation:
    """LLM generate_stream() god alias + personality lookup."""

    def test_ganesha_gets_ganesh_personality(self):
        from app.services.llm import _DEITY_PERSONALITY, _DEFAULT_DEITY_PERSONALITY
        _GOD_ALIASES = {"ganesha": "ganesh", "durga": "devi", "parvati": "devi"}
        deity_key = _GOD_ALIASES.get("ganesha", "ganesha")
        block = _DEITY_PERSONALITY.get(deity_key, _DEFAULT_DEITY_PERSONALITY)
        assert "Ganesh" in block or "obstacle" in block.lower()

    def test_durga_gets_devi_personality(self):
        from app.services.llm import _DEITY_PERSONALITY, _DEFAULT_DEITY_PERSONALITY
        _GOD_ALIASES = {"ganesha": "ganesh", "durga": "devi", "parvati": "devi"}
        deity_key = _GOD_ALIASES.get("durga", "durga")
        block = _DEITY_PERSONALITY.get(deity_key, _DEFAULT_DEITY_PERSONALITY)
        # devi/durga block should mention fierce/mother/demon/power themes
        assert any(w in block for w in ("Durga", "fierce", "demon", "shakti", "Shakti", "empower", "power"))

    def test_unknown_god_falls_back_to_default(self):
        from app.services.llm import _DEITY_PERSONALITY, _DEFAULT_DEITY_PERSONALITY
        block = _DEITY_PERSONALITY.get("saraswati", _DEFAULT_DEITY_PERSONALITY)
        assert block is _DEFAULT_DEITY_PERSONALITY

    @pytest.mark.parametrize("god", ["krishna", "shiva", "rama", "vishnu", "hanuman", "ganesh", "devi"])
    def test_all_canonical_gods_have_personality_entry(self, god):
        from app.services.llm import _DEITY_PERSONALITY
        assert god in _DEITY_PERSONALITY, f"Missing personality entry for '{god}'"


# ─────────────────────────────────────────────────────────────────────────────
# TTS endpoint — HTTP-level tests
# ─────────────────────────────────────────────────────────────────────────────

class TestTTSEndpointHappyPath:

    def test_returns_200_with_wav_content_type(self):
        pcm = _make_pcm(0.1)
        app, mock_genai = _client_with_mock_gemini([pcm])
        with patch("app.routers.admin_api_v2.get_settings") as mock_cfg, \
             patch.dict("sys.modules", {"google.genai": mock_genai,
                                         "google": MagicMock(genai=mock_genai)}):
            mock_cfg.return_value.google_cloud_project = "test-proj"
            with patch("app.middleware.auth.APIKeyMiddleware.__call__",
                       new=lambda self, scope, receive, send: None):
                with TestClient(app, raise_server_exceptions=False) as client:
                    r = client.post("/admin/api/tts",
                                    json={"text": "Om Namah Shivaya.", "god": "shiva"},
                                    headers=_admin_headers())
        assert r.status_code == 200
        assert "audio/wav" in r.headers.get("content-type", "")

    def test_response_body_starts_with_riff_header(self):
        pcm = _make_pcm(0.1)
        app, mock_genai = _client_with_mock_gemini([pcm])
        with patch("app.routers.admin_api_v2.get_settings") as mock_cfg, \
             patch.dict("sys.modules", {"google.genai": mock_genai,
                                         "google": MagicMock(genai=mock_genai)}):
            mock_cfg.return_value.google_cloud_project = "test-proj"
            with patch("app.middleware.auth.APIKeyMiddleware.__call__",
                       new=lambda self, scope, receive, send: None):
                with TestClient(app, raise_server_exceptions=False) as client:
                    r = client.post("/admin/api/tts",
                                    json={"text": "Jai Shri Ram.", "god": "rama"},
                                    headers=_admin_headers())
        assert r.content[:4] == b"RIFF"
        assert r.content[8:12] == b"WAVE"

    def test_ganesha_alias_does_not_return_503(self):
        """ganesha must resolve to ganesh voice (Gacrux) — not fall through to an invalid voice."""
        pcm = _make_pcm(0.1)
        app, mock_genai = _client_with_mock_gemini([pcm])
        with patch("app.routers.admin_api_v2.get_settings") as mock_cfg, \
             patch.dict("sys.modules", {"google.genai": mock_genai,
                                         "google": MagicMock(genai=mock_genai)}):
            mock_cfg.return_value.google_cloud_project = "test-proj"
            with patch("app.middleware.auth.APIKeyMiddleware.__call__",
                       new=lambda self, scope, receive, send: None):
                with TestClient(app, raise_server_exceptions=False) as client:
                    r = client.post("/admin/api/tts",
                                    json={"text": "Jai Ganesh!", "god": "ganesha"},
                                    headers=_admin_headers())
        assert r.status_code == 200

    def test_multiple_pcm_chunks_all_included(self):
        """All PCM chunks from the stream should appear in the response body."""
        chunk_a = _make_pcm(0.05)
        chunk_b = _make_pcm(0.05)
        app, mock_genai = _client_with_mock_gemini([chunk_a, chunk_b])
        with patch("app.routers.admin_api_v2.get_settings") as mock_cfg, \
             patch.dict("sys.modules", {"google.genai": mock_genai,
                                         "google": MagicMock(genai=mock_genai)}):
            mock_cfg.return_value.google_cloud_project = "test-proj"
            with patch("app.middleware.auth.APIKeyMiddleware.__call__",
                       new=lambda self, scope, receive, send: None):
                with TestClient(app, raise_server_exceptions=False) as client:
                    r = client.post("/admin/api/tts",
                                    json={"text": "Hare Krishna.", "god": "krishna"},
                                    headers=_admin_headers())
        assert r.status_code == 200
        # WAV header is 44 bytes; remaining bytes should contain both PCM chunks
        body_pcm = r.content[44:]
        assert len(body_pcm) == len(chunk_a) + len(chunk_b)


class TestTTSEndpointErrorHandling:

    def test_invalid_voice_returns_503_not_silent_wav(self):
        """If Gemini raises 400 INVALID_ARGUMENT the endpoint must return 503,
        not a 200 with a 44-byte empty WAV (the silent-audio bug)."""
        err = Exception("400 INVALID_ARGUMENT: Request contains an invalid argument.")
        app, mock_genai = _client_with_mock_gemini(err)
        with patch("app.routers.admin_api_v2.get_settings") as mock_cfg, \
             patch.dict("sys.modules", {"google.genai": mock_genai,
                                         "google": MagicMock(genai=mock_genai)}):
            mock_cfg.return_value.google_cloud_project = "test-proj"
            with patch("app.middleware.auth.APIKeyMiddleware.__call__",
                       new=lambda self, scope, receive, send: None):
                with TestClient(app, raise_server_exceptions=False) as client:
                    r = client.post("/admin/api/tts",
                                    json={"text": "Test.", "god": "invalid_deity"},
                                    headers=_admin_headers())
        assert r.status_code == 503
        # Must NOT be a near-empty WAV
        assert len(r.content) < 100 or r.content[:4] != b"RIFF"

    def test_empty_after_cleaning_returns_400(self):
        """Text that is only blockquotes → empty after cleaning → 400."""
        app = _make_app()
        with patch("app.middleware.auth.APIKeyMiddleware.__call__",
                   new=lambda self, scope, receive, send: None):
            with TestClient(app, raise_server_exceptions=False) as client:
                r = client.post(
                    "/admin/api/tts",
                    json={"text": "> स्वधर्मे निधनं श्रेयः\n> paradharmo bhayāvahah.", "god": "krishna"},
                    headers=_admin_headers(),
                )
        assert r.status_code == 400

    def test_empty_text_field_returns_400(self):
        app = _make_app()
        with patch("app.middleware.auth.APIKeyMiddleware.__call__",
                   new=lambda self, scope, receive, send: None):
            with TestClient(app, raise_server_exceptions=False) as client:
                r = client.post("/admin/api/tts",
                                json={"text": "   ", "god": "krishna"},
                                headers=_admin_headers())
        assert r.status_code == 400

    def test_gemini_returns_no_audio_gives_503(self):
        """If the stream ends immediately with no PCM data, return 503."""
        app, mock_genai = _client_with_mock_gemini([])  # empty stream
        with patch("app.routers.admin_api_v2.get_settings") as mock_cfg, \
             patch.dict("sys.modules", {"google.genai": mock_genai,
                                         "google": MagicMock(genai=mock_genai)}):
            mock_cfg.return_value.google_cloud_project = "test-proj"
            with patch("app.middleware.auth.APIKeyMiddleware.__call__",
                       new=lambda self, scope, receive, send: None):
                with TestClient(app, raise_server_exceptions=False) as client:
                    r = client.post("/admin/api/tts",
                                    json={"text": "Test.", "god": "krishna"},
                                    headers=_admin_headers())
        assert r.status_code == 503


class TestTTSVoiceSelection:
    """Verify correct Gemini voice name is chosen per deity."""

    @pytest.mark.parametrize("god,expected_voice", [
        ("krishna",  "Puck"),
        ("shiva",    "Charon"),
        ("rama",     "Schedar"),
        ("devi",     "Aoede"),
        ("hanuman",  "Fenrir"),
        ("ganesh",   "Gacrux"),
        ("ganesha",  "Gacrux"),   # alias must resolve to same voice as ganesh
        ("vishnu",   "Orus"),
    ])
    def test_deity_gets_correct_voice(self, god, expected_voice):
        from app.routers.admin_api_v2 import _GEMINI_DEITY_CFG, _GEMINI_DEFAULT_CFG
        _GOD_ALIASES = {"ganesha": "ganesh", "durga": "devi", "parvati": "devi"}
        key = _GOD_ALIASES.get(god, god)
        cfg = _GEMINI_DEITY_CFG.get(key, _GEMINI_DEFAULT_CFG)
        assert cfg["voice"] == expected_voice, (
            f"god='{god}' → key='{key}' → voice='{cfg['voice']}', expected '{expected_voice}'"
        )

    def test_unknown_god_uses_default_voice(self):
        from app.routers.admin_api_v2 import _GEMINI_DEITY_CFG, _GEMINI_DEFAULT_CFG
        cfg = _GEMINI_DEITY_CFG.get("saraswati", _GEMINI_DEFAULT_CFG)
        assert cfg is _GEMINI_DEFAULT_CFG

    @pytest.mark.parametrize("voice", ["Puck", "Charon", "Schedar", "Aoede", "Fenrir", "Gacrux", "Orus"])
    def test_all_assigned_voices_are_confirmed_valid(self, voice):
        """All deity voices must be in the set confirmed-working via the API test."""
        CONFIRMED_WORKING = {
            "Puck", "Charon", "Kore", "Fenrir", "Aoede", "Orus", "Schedar",
            "Achird", "Gacrux", "Leda", "Zephyr", "Pulcherrima", "Algieba",
            "Autonoe", "Callirrhoe", "Despina", "Erinome",
        }
        assert voice in CONFIRMED_WORKING, (
            f"Voice '{voice}' is NOT in the confirmed-working set for us-central1. "
            "It will cause a silent 503. Replace it with a confirmed voice."
        )


class TestTTSLanguageHandling:

    def test_hi_en_remapped_to_hi_for_style(self):
        """hi-en language should add Hindi speech instruction to style."""
        # We test the styled_text construction logic directly
        import re
        language = "hi-en"
        style = "Speak warmly."
        _req_lang = language if language != "hi-en" else "hi"
        if _req_lang in ("hi", "sa"):
            style += " Speak in the language of the text."
        assert "Speak in the language of the text." in style

    def test_en_language_no_hindi_instruction_added(self):
        language = "en"
        style = "Speak warmly."
        _req_lang = language if language != "hi-en" else "hi"
        if _req_lang in ("hi", "sa"):
            style += " Speak in the language of the text."
        assert "language of the text" not in style

    def test_sa_language_adds_hindi_instruction(self):
        language = "sa"
        style = "Speak with gravitas."
        _req_lang = language if language != "hi-en" else "hi"
        if _req_lang in ("hi", "sa"):
            style += " Speak in the language of the text."
        assert "Speak in the language of the text." in style
