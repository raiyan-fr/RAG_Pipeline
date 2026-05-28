"""Tests for the post-stream citation sanitizer.

Covers:
  - _sanitize_response_citations()  — pure-function unit tests (11 cases)
  - WSCorrectionMessage             — schema serialisation
  - WebSocket /ws/chat              — correction frame sent / not sent
  - Admin SSE /admin/api/profiles/test — correction event sent / not sent
  - Sanitizer is a no-op when allowed_titles is empty (LLM-only mode)
  - Sanitizer is a no-op when all citations are from the retrieved context

IMPORTANT — WS test design note
---------------------------------
After the server finishes processing a query it loops back to
`await websocket.receive_text()` waiting for the NEXT query.  Calling
ws.receive_text() at that point deadlocks the test.

Protocol after one query:
  tokens... → sources → done → (correction?) → (suggestions?)

FakeLLM.generate_suggestions returns [], so no suggestions frame is sent.
When the sanitizer fires it sends ONE extra correction frame before the
server loops.  When it doesn't fire it sends nothing extra.

Rules:
  * Test expects correction  → stop reading at "correction"
  * Test expects no correction → stop reading at "done"
Never call ws.receive_text() after the expected last frame.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.document import DocumentChunk
from app.models.schemas import WSCorrectionMessage
from app.services.llm import _sanitize_response_citations


# ─────────────────────────────────────────────────────────────────────────────
# Shared helpers
# ─────────────────────────────────────────────────────────────────────────────

def _chunk(title: str, text: str = "Sample text", god: str = "khatoo_shyam") -> DocumentChunk:
    return DocumentChunk(
        chunk_id=f"chunk-{title[:8]}",
        doc_id="doc-1",
        text=text,
        embedding=None,
        language="en",
        chunk_index=0,
        char_start=0,
        char_end=len(text),
        metadata={"title": title, "god": god},
        created_at=datetime.now(timezone.utc),
    )


def _parse_sse(body: str) -> list[dict]:
    """Parse all data: lines from a text/event-stream response body."""
    return [
        json.loads(line[6:])
        for line in body.splitlines()
        if line.startswith("data: ")
    ]


def _ws_collect(ws, stop_types: set[str]) -> list[dict]:
    """Read WS frames until a frame whose type is in stop_types is received.

    The terminal frame IS included in the returned list.  Nothing is read
    after it.  This avoids deadlocking when the server is blocked waiting
    for the next client query.
    """
    messages: list[dict] = []
    while True:
        msg = json.loads(ws.receive_text())
        messages.append(msg)
        if msg["type"] in stop_types:
            break
    return messages


# ─────────────────────────────────────────────────────────────────────────────
# Unit tests: _sanitize_response_citations
# ─────────────────────────────────────────────────────────────────────────────

class TestSanitizeResponseCitations:

    def test_removes_blockquote_citing_unallowed_scripture(self):
        """Gita citation is removed when only Skanda Purana is in context."""
        allowed = {"skanda purana"}
        text = (
            "Mere bhakt, puja ke baare mein maine kaha —\n"
            "\n"
            "> पत्रं पुष्पं फलं तोयं\n"
            "> — Bhagavad Gita 9.26\n"
            "\n"
            "Bas saccha prem chahiye."
        )
        result = _sanitize_response_citations(text, allowed)
        assert "Bhagavad Gita" not in result
        assert "Bas saccha prem chahiye." in result

    def test_removes_orphaned_intro_sentence(self):
        """The 'introduce' line before a removed blockquote is also stripped."""
        allowed = {"skanda purana"}
        text = (
            "Maine kaha —\n"
            "\n"
            "> कर्मण्येवाधिकारस्ते\n"
            "> — Bhagavad Gita 2.47\n"
            "\n"
            "Yahi sacch hai."
        )
        result = _sanitize_response_citations(text, allowed)
        assert "Maine kaha —" not in result
        assert "Yahi sacch hai." in result

    def test_removes_intro_line_with_no_blank_separator(self):
        """Intro line directly adjacent to blockquote (no blank line) is also removed."""
        allowed = {"skanda purana"}
        text = (
            "Geeta mein maine kaha —\n"
            "> कर्मण्येवाधिकारस्ते\n"
            "> — Bhagavad Gita 2.47\n"
            "Yahi sacch hai."
        )
        result = _sanitize_response_citations(text, allowed)
        assert "Geeta mein maine kaha —" not in result
        assert "Bhagavad Gita" not in result

    def test_keeps_allowed_scripture_citation(self):
        """Blockquotes citing an allowed scripture are not touched."""
        allowed = {"skanda purana"}
        text = (
            "Skanda Purana mein likha hai —\n"
            "\n"
            "> Barbarika ne apna sheesh diya\n"
            "> — Skanda Purana 1.5\n"
            "\n"
            "Yeh sachchi baat hai."
        )
        result = _sanitize_response_citations(text, allowed)
        assert result == text  # completely unchanged

    def test_no_op_when_allowed_titles_empty(self):
        """Empty allowed_titles = no context = sanitizer disabled entirely."""
        text = (
            "Maine kaha —\n"
            "> test verse\n"
            "> — Bhagavad Gita 9.26\n"
            "End."
        )
        result = _sanitize_response_citations(text, set())
        assert result == text

    def test_no_op_when_no_blockquotes(self):
        """Prose-only response with no blockquotes is returned unchanged."""
        allowed = {"skanda purana"}
        text = "Mere liye bas ek phool kaafi hai."
        assert _sanitize_response_citations(text, allowed) == text

    def test_no_op_when_blockquote_has_no_attribution(self):
        """Blockquote without an attribution line is kept as-is."""
        allowed = {"skanda purana"}
        text = (
            "Here is a thought:\n"
            "\n"
            "> This is a general reflection, no scripture cited.\n"
            "\n"
            "Interesting."
        )
        result = _sanitize_response_citations(text, allowed)
        assert result == text

    def test_multiple_blockquotes_only_forbidden_removed(self):
        """Two blockquotes: allowed one kept, forbidden one dropped."""
        allowed = {"skanda purana"}
        text = (
            "First —\n"
            "\n"
            "> A line from Barbarika's story.\n"
            "> — Skanda Purana 2.3\n"
            "\n"
            "Second —\n"
            "\n"
            "> पत्रं पुष्पं फलं तोयं\n"
            "> — Bhagavad Gita 9.26\n"
            "\n"
            "Final."
        )
        result = _sanitize_response_citations(text, allowed)
        assert "Skanda Purana" in result
        assert "Bhagavad Gita" not in result
        assert "Final." in result

    def test_case_insensitive_title_matching(self):
        """Title matching is case-insensitive on the allowed_titles side."""
        # Caller normalises allowed titles to lower before passing
        allowed = {"skanda purana"}   # already lowercased
        text = (
            "Said —\n"
            "> line\n"
            "> — Skanda Purana 1.1\n"   # mixed case in citation
        )
        result = _sanitize_response_citations(text, allowed)
        assert "Skanda Purana" in result   # must NOT be removed

    def test_collapses_extra_blank_lines_after_removal(self):
        """No run of >1 consecutive blank lines in the cleaned output."""
        allowed = {"skanda purana"}
        text = (
            "Opening.\n"
            "\n"
            "Intro —\n"
            "\n"
            "> verse\n"
            "> — Bhagavad Gita 9.26\n"
            "\n"
            "\n"
            "Closing."
        )
        result = _sanitize_response_citations(text, allowed)
        assert "\n\n\n" not in result
        assert "Closing." in result

    def test_returns_original_object_when_nothing_changed(self):
        """Fast path: returns the exact same string object when no block is removed."""
        allowed = {"skanda purana"}
        text = "Pure prose, no blockquote at all."
        result = _sanitize_response_citations(text, allowed)
        assert result is text  # identity check — fast path skips join


# ─────────────────────────────────────────────────────────────────────────────
# Schema: WSCorrectionMessage
# ─────────────────────────────────────────────────────────────────────────────

class TestWSCorrectionMessage:

    def test_default_type_is_correction(self):
        msg = WSCorrectionMessage(text="Corrected reply.")
        assert msg.type == "correction"
        assert msg.text == "Corrected reply."

    def test_serialises_to_json(self):
        msg = WSCorrectionMessage(text="Fixed.")
        d = json.loads(msg.model_dump_json())
        assert d == {"type": "correction", "text": "Fixed."}


# ─────────────────────────────────────────────────────────────────────────────
# Integration: WebSocket /ws/chat
# ─────────────────────────────────────────────────────────────────────────────

class _FakeChunk:
    def __init__(self, chunk_id="c1", text="Sample", language="en", metadata=None):
        self.chunk_id = chunk_id
        self.text = text
        self.language = language
        self.metadata = metadata or {"title": "Scripture"}


class _FakeHistoryService:
    def __init__(self):
        self.saved: list[dict] = []

    async def get_history(self, session_id):
        return []

    async def add_message(self, session_id, role, content):
        self.saved.append({"role": role, "content": content})


@contextmanager
def _build_ws_app(retrieval_chunks, llm_tokens, auth_valid=True):
    from app.routers.chat import router  # noqa: PLC0415

    app = FastAPI()
    app.include_router(router)

    class _FakeRetrieval:
        async def retrieve(self, query, **kwargs):
            return retrieval_chunks

    class _FakeLLM:
        async def generate_stream(self, *args, **kwargs):
            for t in llm_tokens:
                yield t

        async def generate_suggestions(self, *args, **kwargs):
            return []

    history = _FakeHistoryService()

    with patch("app.routers.chat.get_retrieval_service", return_value=_FakeRetrieval()), \
         patch("app.routers.chat.get_llm_service", return_value=_FakeLLM()), \
         patch("app.routers.chat.get_chat_history_service", return_value=history), \
         patch("app.routers.chat.validate_ws_api_key", new_callable=AsyncMock, return_value=auth_valid):
        yield app, history


class TestWSCorrectionFrame:

    def test_correction_frame_sent_and_history_sanitized(self):
        """LLM hallucinates a Gita citation; context is Skanda Purana only.

        Checks:
          1. A 'correction' WS frame is received with the Gita block removed.
          2. Chat history stores the sanitized (no Gita) text.
        """
        chunks = [_FakeChunk("c1", "Barbarika's story", "en", {"title": "Skanda Purana"})]
        gita_response = [
            "Mere bhakt —\n",
            "\n",
            "> पत्रं पुष्पं फलं तोयं\n",
            "> — Bhagavad Gita 9.26\n",
            "\n",
            "Bas saccha prem chahiye.",
        ]

        with _build_ws_app(chunks, gita_response) as (app, history):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "key"}))
                ws.send_text(json.dumps({
                    "query": "puja kaise karein?",
                    "session_id": "sess-san-1",
                    "uid": "uid-1",
                    "god": "khatoo_shyam",
                }))
                # Sanitizer fires → 'correction' is the last frame for this query.
                # Stop there; reading further would deadlock (server awaits next query).
                messages = _ws_collect(ws, stop_types={"correction", "error"})

        types = [m["type"] for m in messages]
        assert "token" in types
        assert "sources" in types
        assert "done" in types
        assert "correction" in types, f"Expected 'correction'; got: {types}"

        correction = next(m for m in messages if m["type"] == "correction")
        assert "Bhagavad Gita" not in correction["text"]
        assert "Bas saccha prem chahiye." in correction["text"]

        # History must store the sanitized version
        assistant = next(m for m in history.saved if m["role"] == "assistant")
        assert "Bhagavad Gita" not in assistant["content"]
        assert "Bas saccha prem chahiye." in assistant["content"]

    def test_no_correction_when_citation_is_allowed(self):
        """Citation from retrieved scripture → no correction frame emitted."""
        chunks = [_FakeChunk("c1", "Barbarika's story", "en", {"title": "Skanda Purana"})]
        allowed_response = [
            "Skanda Purana mein kaha —\n",
            "\n",
            "> Barbarika ne apna sheesh diya\n",
            "> — Skanda Purana 1.5\n",
            "\n",
            "Yeh sachchi baat hai.",
        ]

        with _build_ws_app(chunks, allowed_response) as (app, history):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "key"}))
                ws.send_text(json.dumps({
                    "query": "tell me about Barbarika",
                    "session_id": "sess-san-2",
                    "uid": "uid-2",
                }))
                # No correction expected → stop at 'done'
                messages = _ws_collect(ws, stop_types={"done", "error"})

        types = [m["type"] for m in messages]
        assert "correction" not in types
        assert "done" in types

        assistant = next(m for m in history.saved if m["role"] == "assistant")
        assert "Skanda Purana" in assistant["content"]

    def test_no_correction_when_no_context_retrieved(self):
        """No chunks → sanitizer disabled → no correction even if response has Gita citation."""
        chunks: list = []
        response_with_gita = [
            "Maine kaha —\n",
            "> verse\n",
            "> — Bhagavad Gita 9.26\n",
            "End.",
        ]

        with _build_ws_app(chunks, response_with_gita) as (app, history):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "key"}))
                ws.send_text(json.dumps({
                    "query": "hello",
                    "session_id": "sess-san-3",
                    "uid": "uid-3",
                }))
                messages = _ws_collect(ws, stop_types={"done", "error"})

        types = [m["type"] for m in messages]
        assert "correction" not in types
        assert "done" in types


# ─────────────────────────────────────────────────────────────────────────────
# Integration: Admin SSE /admin/api/profiles/test
# ─────────────────────────────────────────────────────────────────────────────

def _make_admin_app():
    async def _noop():
        pass

    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.init_language_config", side_effect=_noop), \
         patch("app.dependencies.AsyncClient"), \
         patch("app.services.embedding.EmbeddingService.__init__", return_value=None), \
         patch("app.services.llm.LLMService.__init__", return_value=None):
        from app.main import app  # noqa: PLC0415
        return app


def _mock_retrieval_svc(chunks):
    svc = MagicMock()
    svc.retrieve = AsyncMock(return_value=chunks)
    return svc


def _mock_llm_svc(tokens):
    async def _gen(*args, **kwargs):
        for t in tokens:
            yield t

    svc = MagicMock()
    svc.generate_stream = MagicMock(side_effect=_gen)
    svc.generate_suggestions = AsyncMock(return_value=[])
    return svc


class TestSSECorrectionEvent:

    def test_correction_event_emitted_for_forbidden_citation(self):
        """SSE: Gita citation stripped when only Skanda Purana was retrieved."""
        app = _make_admin_app()
        chunks = [_chunk("Skanda Purana", "Barbarika's story")]
        tokens = [
            "Mere bhakt —\n\n",
            "> पत्रं पुष्पं\n",
            "> — Bhagavad Gita 9.26\n\n",
            "Bas saccha prem.",
        ]

        with patch("app.dependencies.get_retrieval_service", return_value=_mock_retrieval_svc(chunks)), \
             patch("app.dependencies.get_llm_service", return_value=_mock_llm_svc(tokens)):
            with TestClient(app) as client:
                r = client.post(
                    "/admin/api/profiles/test",
                    json={
                        "query": "puja ke baare mein batao",
                        "language": "hi-en",
                        "god": "khatoo_shyam",
                        "system_prompt_override": "You are Shyam.",
                    },
                )

        assert r.status_code == 200
        events = _parse_sse(r.text)
        types = [e["type"] for e in events]

        assert "correction" in types, f"Expected correction event; got: {types}"
        correction = next(e for e in events if e["type"] == "correction")
        assert "Bhagavad Gita" not in correction["text"]
        assert "Bas saccha prem." in correction["text"]

        # done must still appear
        assert "done" in types

    def test_no_correction_event_when_citation_is_in_context(self):
        """SSE: No correction when citation matches retrieved chunk title."""
        app = _make_admin_app()
        chunks = [_chunk("Skanda Purana", "Barbarika's story")]
        tokens = [
            "Skanda Purana mein kaha —\n\n",
            "> Barbarika ne diya apna sheesh.\n",
            "> — Skanda Purana 2.1\n\n",
            "Yeh sachchi baat hai.",
        ]

        with patch("app.dependencies.get_retrieval_service", return_value=_mock_retrieval_svc(chunks)), \
             patch("app.dependencies.get_llm_service", return_value=_mock_llm_svc(tokens)):
            with TestClient(app) as client:
                r = client.post(
                    "/admin/api/profiles/test",
                    json={
                        "query": "tell me about sacrifice",
                        "language": "hi-en",
                        "god": "khatoo_shyam",
                    },
                )

        events = _parse_sse(r.text)
        types = [e["type"] for e in events]
        assert "correction" not in types
        assert "done" in types

    def test_no_correction_event_when_no_context_retrieved(self):
        """SSE: No chunks → sanitizer disabled → no correction even with Gita citation."""
        app = _make_admin_app()
        chunks: list = []
        tokens = [
            "Maine kaha —\n",
            "> verse\n",
            "> — Bhagavad Gita 9.26\n",
            "End.",
        ]

        with patch("app.dependencies.get_retrieval_service", return_value=_mock_retrieval_svc(chunks)), \
             patch("app.dependencies.get_llm_service", return_value=_mock_llm_svc(tokens)):
            with TestClient(app) as client:
                r = client.post(
                    "/admin/api/profiles/test",
                    json={"query": "test", "language": "en"},
                )

        events = _parse_sse(r.text)
        types = [e["type"] for e in events]
        assert "correction" not in types
        assert "done" in types
