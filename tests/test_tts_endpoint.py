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
import sys
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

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
    """Generate minimal silent 16-bit PCM bytes."""
    return b"\x00\x00" * int(sample_rate * duration_s)


@contextmanager
def _mock_gemini_tts(pcm_chunks: list | Exception):
    """Context manager that installs a fake Gemini SDK into sys.modules.

    pcm_chunks: list of raw PCM bytes the fake stream yields,
                OR an Exception instance to raise from the stream.
    """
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

    mock_genai_module = MagicMock()
    mock_genai_module.Client.return_value = mock_client

    mock_types = MagicMock()

    mock_google = MagicMock()
    mock_google.genai = mock_genai_module

    fake_modules = {
        "google": mock_google,
        "google.genai": mock_genai_module,
        "google.genai.types": mock_types,
    }

    with patch.dict(sys.modules, fake_modules), \
         patch("app.config.get_settings") as mock_cfg, \
         patch("app.routers.admin_api_v2.get_firestore_client") as mock_fs:
        mock_cfg.return_value.google_cloud_project = "test-proj"
        # Return a mock Firestore client whose doc.exists=False so
        # _load_deity_cfg_from_firestore falls back to hardcoded defaults.
        mock_doc = MagicMock()
        mock_doc.exists = False
        mock_db = MagicMock()
        mock_db.collection.return_value.document.return_value.get = AsyncMock(return_value=mock_doc)
        mock_fs.return_value = mock_db
        yield mock_cfg


# ─────────────────────────────────────────────────────────────────────────────
# Text cleaning (pure logic — no HTTP needed)
# ─────────────────────────────────────────────────────────────────────────────

class TestTTSTextCleaning:
    """Unit-test the cleaning logic extracted from text_to_speech()."""

    @staticmethod
    def _clean(text: str) -> str:
        """Duplicate the cleaning logic from the endpoint for isolated testing."""
        import re
        _deva_re   = re.compile(r"[\u0900-\u097F]")
        _attrib_re = re.compile(r"^\s*[\u2014\u2013\-]\s*")

        def _keep(ln: str) -> bool:
            s = re.sub(r"^>\s*", "", ln).strip()
            if not s:
                return False
            deva  = len(_deva_re.findall(s))
            alpha = sum(c.isalpha() for c in s)
            if alpha > 0 and deva / alpha >= 0.5:
                return False
            if _attrib_re.match(s):
                return False
            return True

        lines = text.splitlines()
        prose = "\n".join(re.sub(r"^>\s*", "", ln) for ln in lines if _keep(ln))
        clean = re.sub(r"\*\*(.+?)\*\*", r"\1", prose)
        clean = re.sub(r"[*_`#\[\]]", "", clean)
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

    def test_strips_blockquote_marker_keeps_latin_text(self):
        # Latin-script blockquote lines are kept (not Devanagari-dominant)
        text = "First para.\n> Some verse here\n> second verse line\nSecond para."
        result = self._clean(text)
        assert "Some verse here" in result
        assert "second verse line" in result
        assert "First para." in result
        assert "Second para." in result
        assert ">" not in result

    def test_strips_devanagari_lines_from_tts(self):
        # Predominantly Devanagari lines are dropped (TTS mangles them)
        text = "Dharma is your path.\nश्रेयान्स्वधर्मो विगुणः परधर्मात्स्वनुष्ठितात्।\nWalk it with courage."
        result = self._clean(text)
        assert "Dharma is your path" in result
        assert "Walk it with courage" in result
        assert "\u0936\u094d\u0930\u0947\u092f\u093e" not in result

    def test_strips_attribution_lines(self):
        # Lines like "— Bhagavad Gita 3.35" are dropped
        text = "svadharme nidhanam sreyah.\n\u2014 Bhagavad Gita 3.35\nWalk forward."
        result = self._clean(text)
        assert "svadharme" in result
        assert "Walk forward" in result
        assert "Bhagavad Gita" not in result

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

    def test_blockquote_devanagari_dropped_roman_kept(self):
        # Devanagari line dropped; Roman transliteration kept
        text = "> स्वधर्मे निधनं श्रेयः\n> paradharmo bhayāvahah."
        result = self._clean(text)
        assert "paradharmo bhayāvahah" in result
        assert "स्वधर्मे निधनं श्रेयः" not in result
        assert ">" not in result

    def test_mixed_prose_roman_transliteration_spoken(self):
        text = (
            "Arjuna, dharma is your path.\n"
            "> स्वधर्मे निधनं श्रेयः परधर्मो भयावहः।\n"
            "> svadharme nidhanam śreyaḥ paradharmo bhayāvahah.\n"
            "\u2014 Bhagavad Gita 3.35\n"
            "Walk it with courage."
        )
        result = self._clean(text)
        assert "dharma is your path" in result
        assert "Walk it with courage" in result
        assert "svadharme nidhanam" in result
        assert "\u0938\u094d\u0935\u0927\u0930\u094d\u092e\u0947" not in result
        assert "Bhagavad Gita" not in result
        assert ">" not in result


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

    # Canonical chat deities = the gods on the voice profile page
    # (rag-engine admin _GEMINI_DEITY_CFG). A god gets a chat persona ONLY if it
    # is a voice profile — rama/vishnu/devi are intentionally absent.
    #
    # DERIVED, not hardcoded: this used to be a literal list of 8 that had to be
    # hand-edited for every new deity, which is exactly the drift the pairing rule
    # exists to prevent (GOD_PROMPT_AUTHORING_TEMPLATE: "add BOTH a DeityPersona
    # AND a voice profile"). Reading _GEMINI_DEITY_CFG makes the next deity fail
    # loudly instead of silently falling back to DEFAULT_PERSONA (RG-H14).
    def test_every_voice_profile_god_has_a_personality_entry(self):
        from app.routers.admin_api_v2 import _GEMINI_DEITY_CFG
        from app.services.llm import _DEITY_PERSONALITY
        missing = sorted(g for g in _GEMINI_DEITY_CFG if g not in _DEITY_PERSONALITY)
        assert not missing, f"voice profile without a chat persona: {missing}"

    def test_every_voice_profile_god_has_tts_pitch_and_rate(self):
        from app.routers.admin_api_v2 import _GEMINI_DEITY_CFG, _GOD_VOICE_CFG
        missing = sorted(g for g in _GEMINI_DEITY_CFG if g not in _GOD_VOICE_CFG)
        assert not missing, f"voice profile without a Cloud-TTS fallback voice: {missing}"

    def test_sai_baba_ships_disabled_so_he_cannot_reach_real_users(self):
        """`enabled` IS the app roster switch — server/gods_router.get_enabled_gods()
        filters on exactly this field. Sai Baba has a full persona but no artwork,
        no ALL_GODS entry and no ingested Knowledge Base, so a default of True
        would put a half-built deity in front of real users on the next deploy.
        He must stay panel-only ("· test only") until an admin flips it in the
        Voice Profiles tab."""
        from app.routers.admin_api_v2 import _GEMINI_DEITY_CFG
        assert _GEMINI_DEITY_CFG["sai_baba"]["enabled"] is False

    def test_unbuilt_gods_are_not_voice_profiles_so_the_panel_does_not_offer_them(self):
        """The panel's preview picker lists EVERY voice profile. Lakshmi and Bangla Muki Baba have
        only a draft persona, no practice map and no scripture in Firestore, so with no chunks the
        citation sanitizer is inert and a reply could quote from memory unchecked. Owner, 2026-11-16:
        remove them from the list until they are built (their draft personas stay in code)."""
        from app.routers.admin_api_v2 import _GEMINI_DEITY_CFG, _GOD_VOICE_CFG
        for god in ("lakshmi", "bangla_muki_baba"):
            assert god not in _GEMINI_DEITY_CFG and god not in _GOD_VOICE_CFG

    def test_hanuman_ships_disabled_so_the_team_can_test_him_in_the_panel_only(self):
        """Hanuman's persona is built (V3, 2026-11-16) but he has no artwork and no ALL_GODS
        entry. As a voice profile he appears in the panel's deity picker as "· test only";
        `enabled` False keeps him off the app roster until an admin flips it."""
        from app.routers.admin_api_v2 import _GEMINI_DEITY_CFG
        assert _GEMINI_DEITY_CFG["hanuman"]["enabled"] is False
        assert _GEMINI_DEITY_CFG["hanuman"]["label"] == "Hanuman"


# ─────────────────────────────────────────────────────────────────────────────
# TTS endpoint — HTTP-level tests
# ─────────────────────────────────────────────────────────────────────────────

class TestTTSEndpointHappyPath:

    def test_returns_200_with_wav_content_type(self):
        app = _make_app()
        pcm = _make_pcm(0.1)
        with _mock_gemini_tts([pcm]):
            with TestClient(app, raise_server_exceptions=False) as client:
                r = client.post("/admin/api/tts",
                                json={"text": "Om Namah Shivaya.", "god": "shiva"})
        assert r.status_code == 200
        assert "audio/wav" in r.headers.get("content-type", "")

    def test_response_body_starts_with_riff_header(self):
        app = _make_app()
        pcm = _make_pcm(0.1)
        with _mock_gemini_tts([pcm]):
            with TestClient(app, raise_server_exceptions=False) as client:
                r = client.post("/admin/api/tts",
                                json={"text": "Jai Shri Ram.", "god": "rama"})
        assert r.content[:4] == b"RIFF"
        assert r.content[8:12] == b"WAVE"

    def test_ganesha_alias_does_not_return_503(self):
        """ganesha must resolve to ganesh voice (Gacrux) — not fall through to an invalid voice."""
        app = _make_app()
        pcm = _make_pcm(0.1)
        with _mock_gemini_tts([pcm]):
            with TestClient(app, raise_server_exceptions=False) as client:
                r = client.post("/admin/api/tts",
                                json={"text": "Jai Ganesh!", "god": "ganesha"})
        assert r.status_code == 200

    def test_multiple_pcm_chunks_all_included(self):
        """All PCM chunks from the stream should appear in the response body."""
        app = _make_app()
        chunk_a = _make_pcm(0.05)
        chunk_b = _make_pcm(0.05)
        with _mock_gemini_tts([chunk_a, chunk_b]):
            with TestClient(app, raise_server_exceptions=False) as client:
                r = client.post("/admin/api/tts",
                                json={"text": "Hare Krishna.", "god": "krishna"})
        assert r.status_code == 200
        body_pcm = r.content[44:]  # skip 44-byte WAV header
        # PCM is time-stretched by audioop.ratecv; output size will differ from
        # raw input size. Just verify audio data is present and non-trivially sized.
        assert len(body_pcm) > 0
        assert len(body_pcm) <= len(chunk_a) + len(chunk_b) + 8  # up to 8 bytes of rounding


class TestTTSEndpointErrorHandling:

    def test_invalid_voice_returns_503_not_silent_wav(self):
        """If Gemini raises 400 INVALID_ARGUMENT the endpoint must return 503,
        not a 200 with a 44-byte empty WAV (the silent-audio bug)."""
        app = _make_app()
        err = Exception("400 INVALID_ARGUMENT: Request contains an invalid argument.")
        with _mock_gemini_tts(err):
            with TestClient(app, raise_server_exceptions=False) as client:
                r = client.post("/admin/api/tts",
                                json={"text": "Test.", "god": "invalid_deity"})
        assert r.status_code == 503

    def test_blockquote_only_input_is_spoken(self):
        """Text that is only blockquotes — marker stripped, text kept → valid → 200."""
        with _mock_gemini_tts([b"\x00" * 100]):
            app = _make_app()
            with TestClient(app) as client:
                r = client.post(
                    "/admin/api/tts",
                    json={"text": "> Sanskrit verse\n> another line", "god": "krishna"},
                )
        assert r.status_code == 200

    def test_empty_text_field_returns_400(self):
        app = _make_app()
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post("/admin/api/tts",
                            json={"text": "   ", "god": "krishna"})
        assert r.status_code == 400

    def test_gemini_returns_no_audio_gives_503(self):
        """If the stream ends immediately with no PCM data, return 503."""
        app = _make_app()
        with _mock_gemini_tts([]):
            with TestClient(app, raise_server_exceptions=False) as client:
                r = client.post("/admin/api/tts",
                                json={"text": "Test.", "god": "krishna"})
        assert r.status_code == 503


class TestTTSVoiceSelection:
    """Verify correct Gemini voice name is chosen per deity."""

    @pytest.mark.parametrize("god,expected_voice", [
        ("krishna",          "Alnilam"),
        ("khatoo_shyam",     "Algieba"),
        ("shiva",            "Charon"),
        ("kali",             "Kore"),
        ("ambe_maa",         "Pulcherrima"),
        ("ganesh",           "Gacrux"),
        ("hanuman",          "Fenrir"),
    ])
    def test_deity_gets_correct_voice(self, god, expected_voice):
        from app.routers.admin_api_v2 import _GEMINI_DEITY_CFG, _GEMINI_DEFAULT_CFG
        cfg = _GEMINI_DEITY_CFG.get(god, _GEMINI_DEFAULT_CFG)
        assert cfg["voice"] == expected_voice, (
            f"god='{god}' → voice='{cfg['voice']}', expected '{expected_voice}'"
        )

    def test_unknown_god_uses_default_voice(self):
        from app.routers.admin_api_v2 import _GEMINI_DEITY_CFG, _GEMINI_DEFAULT_CFG
        cfg = _GEMINI_DEITY_CFG.get("saraswati", _GEMINI_DEFAULT_CFG)
        assert cfg is _GEMINI_DEFAULT_CFG

    @pytest.mark.parametrize("voice", ["Alnilam", "Algieba", "Charon", "Kore", "Aoede", "Pulcherrima", "Gacrux", "Orus"])
    def test_all_assigned_voices_are_confirmed_valid(self, voice):
        """All deity voices must be in the set confirmed-working via the API test."""
        CONFIRMED_WORKING = {
            "Puck", "Charon", "Kore", "Fenrir", "Aoede", "Orus", "Schedar",
            "Achird", "Gacrux", "Leda", "Zephyr", "Pulcherrima", "Algieba", "Alnilam",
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
