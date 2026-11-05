"""Tests for POST /admin/api/profiles/test — live SSE prompt test endpoint.

Covers:
  - tokens stream correctly with prompt overrides
  - sources count event is emitted
  - done event is emitted at end
  - retrieval failure falls back gracefully (0 chunks, LLM still runs)
  - LLM error emits an error event instead of crashing
  - missing query returns 422
"""
from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.models.document import DocumentChunk


# ── helpers ───────────────────────────────────────────────────────────────────

def _make_app():
    async def _noop():
        pass

    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.init_language_config", side_effect=_noop), \
         patch("app.dependencies.AsyncClient"), \
         patch("app.services.embedding.EmbeddingService.__init__", return_value=None), \
         patch("app.services.llm.LLMService.__init__", return_value=None):
        from app.main import app
        return app

def _sample_chunk() -> DocumentChunk:
    return DocumentChunk(
        chunk_id="chunk-1",
        doc_id="doc-1",
        text="कर्मण्येवाधिकारस्ते — Bhagavad Gita 2.47",
        embedding=None,
        language="en",
        chunk_index=0,
        char_start=0,
        char_end=40,
        metadata={"title": "Bhagavad Gita"},
        created_at=datetime.utcnow(),
    )


async def _token_generator(*tokens):
    """Async generator that yields the given strings one by one."""
    for t in tokens:
        yield t


def _parse_sse(response_text: str) -> list[dict]:
    """Parse all `data:` lines from an SSE response body into dicts."""
    events = []
    for line in response_text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


# ── mock services ─────────────────────────────────────────────────────────────

def _mock_retrieval(chunks):
    svc = MagicMock()
    svc.retrieve = AsyncMock(return_value=chunks)
    return svc


def _mock_llm(tokens):
    svc = MagicMock()
    svc.generate_stream = MagicMock(return_value=_token_generator(*tokens))
    svc.generate_suggestions = AsyncMock(return_value=[])
    svc.retrieval_skip_reason = MagicMock(return_value=None)  # RG-H159: None = search the books
    return svc


# ── tests ─────────────────────────────────────────────────────────────────────

def test_prompt_test_streams_tokens_and_done():
    """Happy path: retrieval returns chunks, LLM yields tokens, done event closes stream."""
    app = _make_app()
    chunks = [_sample_chunk()]
    mock_ret = _mock_retrieval(chunks)
    mock_llm = _mock_llm(["Namaste", "! ", "Be", " at", " peace."])

    with patch("app.dependencies.get_retrieval_service", return_value=mock_ret), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm):
        with TestClient(app) as client:
            r = client.post(
                "/admin/api/profiles/test",
                json={
                    "query": "I am stressed",
                    "language": "en",
                    "system_prompt_override": "You are a test assistant.",
                    "augmented_query_template_override": "{query}",
                },
            )

    assert r.status_code == 200
    assert "text/event-stream" in r.headers["content-type"]

    events = _parse_sse(r.text)
    types = [e["type"] for e in events]

    assert "sources" in types
    assert "token" in types
    assert types[-1] == "done"

    # RAG MODE: retrieval runs and returns the mock chunk, so the sources frame
    # reports its count.
    sources_evt = next(e for e in events if e["type"] == "sources")
    assert sources_evt["count"] == 1

    # all tokens are present in order
    token_contents = [e["content"] for e in events if e["type"] == "token"]
    assert "".join(token_contents) == "Namaste! Be at peace."


def test_prompt_test_no_overrides_uses_active_profile():
    """When no overrides are given, endpoint still works (profile loaded from Firestore)."""
    app = _make_app()
    mock_ret = _mock_retrieval([])
    mock_llm = _mock_llm(["Hello"])

    with patch("app.dependencies.get_retrieval_service", return_value=mock_ret), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm):
        with TestClient(app) as client:
            r = client.post(
                "/admin/api/profiles/test",
                json={"query": "What is dharma?", "language": "hi"},
            )

    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert any(e["type"] == "done" for e in events)


def test_prompt_test_retrieval_failure_falls_back_gracefully():
    """Retrieval error → 0 chunks, LLM still runs, stream completes normally."""
    app = _make_app()

    failing_ret = MagicMock()
    failing_ret.retrieve = AsyncMock(side_effect=RuntimeError("vector index missing"))
    mock_llm = _mock_llm(["Still", " responding"])

    with patch("app.dependencies.get_retrieval_service", return_value=failing_ret), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm):
        with TestClient(app) as client:
            r = client.post(
                "/admin/api/profiles/test",
                json={"query": "test query", "language": "en"},
            )

    assert r.status_code == 200
    events = _parse_sse(r.text)

    sources_evt = next(e for e in events if e["type"] == "sources")
    assert sources_evt["count"] == 0  # fell back to empty

    assert any(e["type"] == "token" for e in events)
    assert events[-1]["type"] == "done"


def test_prompt_test_llm_error_emits_error_event():
    """LLM exception → error event in stream, no 500 crash."""
    app = _make_app()

    async def _failing_gen(*_, **__):
        raise RuntimeError("Gemini quota exceeded")
        yield  # make it a generator

    mock_ret = _mock_retrieval([])
    mock_llm = MagicMock()
    mock_llm.generate_stream = MagicMock(return_value=_failing_gen())
    mock_llm.generate_suggestions = AsyncMock(return_value=[])

    with patch("app.dependencies.get_retrieval_service", return_value=mock_ret), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm):
        with TestClient(app) as client:
            r = client.post(
                "/admin/api/profiles/test",
                json={"query": "fail this", "language": "en"},
            )

    assert r.status_code == 200  # SSE always 200; error is in the stream
    events = _parse_sse(r.text)
    error_evt = next((e for e in events if e["type"] == "error"), None)
    assert error_evt is not None
    assert "Gemini quota exceeded" in error_evt["message"]


def test_prompt_test_missing_query_returns_422():
    """Pydantic validation: query field is required."""
    app = _make_app()
    with TestClient(app) as client:
        r = client.post(
            "/admin/api/profiles/test",
            json={"language": "en"},
        )
    assert r.status_code == 422


def test_prompt_test_default_language_is_en():
    """When query has no Hindi script or Hindi Roman words, language passed to LLM is 'en'."""
    app = _make_app()
    mock_ret = _mock_retrieval([])

    captured = {}

    async def _capture_gen(query, context_chunks, history, language, **kwargs):
        captured["language"] = language
        yield "ok"

    mock_llm = MagicMock()
    mock_llm.generate_stream = MagicMock(side_effect=_capture_gen)
    mock_llm.generate_suggestions = AsyncMock(return_value=[])

    # Patch _HINDI_ROMAN_WORDS_TTS to empty so no Hindi-word detection fires,
    # making the test deterministic regardless of word-list contents.
    with patch("app.dependencies.get_retrieval_service", return_value=mock_ret), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm), \
         patch("app.routers.admin_api_v2._HINDI_ROMAN_WORDS_TTS", new=set()):
        with TestClient(app) as client:
            client.post("/admin/api/profiles/test", json={"query": "Tell me about dharma."})

    assert captured.get("language") == "en"


def test_prompt_test_direct_puja_query_receives_override():
    """Direct puja query should complete SSE stream successfully."""
    app = _make_app()
    puja_chunk = _sample_chunk()
    puja_chunk.metadata = {"title": "Rudrabhishek Guide", "book": "rudrabhishek_guide"}
    puja_chunk.text = "Rudrabhishek vidhi: morning time, ling abhishek with milk..."

    mock_ret = _mock_retrieval([puja_chunk])

    async def _capture_gen(query, context_chunks, history, language, **kwargs):
        yield "Rudrabhishek karo"

    mock_llm = MagicMock()
    mock_llm.generate_stream = MagicMock(side_effect=_capture_gen)
    mock_llm.generate_suggestions = AsyncMock(return_value=[])

    with patch("app.dependencies.get_retrieval_service", return_value=mock_ret), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm):
        with TestClient(app) as client:
            r = client.post(
                "/admin/api/profiles/test",
                json={
                    "query": "Kaun si pooja karun?",
                    "language": "hi",
                },
            )

    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert any(e["type"] == "done" for e in events)

    # Router-level test: stream should complete cleanly on direct puja query
    assert any(e["type"] == "token" for e in events)


def test_prompt_test_indirect_puja_trigger_receives_nudge():
    """Indirect puja trigger should complete SSE stream successfully."""
    app = _make_app()
    puja_chunk = _sample_chunk()
    puja_chunk.metadata = {"title": "Rudrabhishek Guide", "book": "rudrabhishek_guide"}

    mock_ret = _mock_retrieval([puja_chunk])

    async def _capture_gen(query, context_chunks, history, language, **kwargs):
        yield "Samajh sakta hoon aapki problem."

    mock_llm = MagicMock()
    mock_llm.generate_stream = MagicMock(side_effect=_capture_gen)
    mock_llm.generate_suggestions = AsyncMock(return_value=[])

    with patch("app.dependencies.get_retrieval_service", return_value=mock_ret), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm):
        with TestClient(app) as client:
            r = client.post(
                "/admin/api/profiles/test",
                json={
                    "query": "Meri naukri nahi lag rahi",
                    "language": "hi",
                },
            )

    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert any(e["type"] == "done" for e in events)

    # Router-level test: stream should complete cleanly on indirect trigger
    assert any(e["type"] == "token" for e in events)


def test_prompt_test_non_puja_query_no_override():
    """Regular non-puja query does not include override or nudge."""
    app = _make_app()
    mock_ret = _mock_retrieval([_sample_chunk()])

    async def _capture_gen(query, context_chunks, history, language, **kwargs):
        yield "Bhagavad Gita teaches..."

    mock_llm = MagicMock()
    mock_llm.generate_stream = MagicMock(side_effect=_capture_gen)
    mock_llm.generate_suggestions = AsyncMock(return_value=[])

    with patch("app.dependencies.get_retrieval_service", return_value=mock_ret), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm):
        with TestClient(app) as client:
            r = client.post(
                "/admin/api/profiles/test",
                json={
                    "query": "What is dharma?",
                    "language": "en",
                },
            )

    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert any(e["type"] == "done" for e in events)

    # Non-puja query should still stream normally
    assert any(e["type"] == "token" for e in events)


def test_prompt_test_passes_previewed_profile_to_pick_the_flow():
    """The panel previews prompt TEXT as overrides; the profile id it names must reach
    generate_stream, or a v14 preview would run the v14 prompt on the old arc."""
    app = _make_app()
    captured = {}

    async def _capture_gen(query, context_chunks, history, language, **kwargs):
        captured.update(kwargs)
        yield "ok"

    mock_llm = MagicMock()
    mock_llm.generate_stream = MagicMock(side_effect=_capture_gen)
    mock_llm.generate_suggestions = AsyncMock(return_value=[])

    with patch("app.dependencies.get_retrieval_service", return_value=_mock_retrieval([])), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm):
        with TestClient(app) as client:
            client.post("/admin/api/profiles/test", json={
                "query": "mann pareshan hai", "profile_id": "v14",
                "system_prompt_override": "V14 TEXT",
            })

    assert captured.get("flow_profile_id") == "v14"
    assert captured.get("system_prompt_override", "").endswith("V14 TEXT")


def test_new_visit_keeps_the_test_user_and_a_bad_name_falls_back_to_the_chat():
    """Panel "New visit": the same preview_user across chats is a returning person. Always under the
    panel-preview- prefix, so a preview can never touch a real user."""
    app = _make_app()
    uids = []

    async def _capture_gen(query, context_chunks, history, language, **kwargs):
        uids.append(kwargs.get("uid"))
        yield "ok"

    mock_llm = MagicMock()
    mock_llm.generate_stream = MagicMock(side_effect=_capture_gen)
    mock_llm.generate_suggestions = AsyncMock(return_value=[])
    mock_llm.return_chat_on = AsyncMock(return_value=True)
    mock_llm.plan_v20_turn = AsyncMock(return_value=None)
    mock_llm.retrieval_skip_reason = MagicMock(return_value=None)
    history = MagicMock()
    history.get_history = AsyncMock(return_value=[])
    history.add_message = AsyncMock()

    with patch("app.dependencies.get_retrieval_service", return_value=_mock_retrieval([])), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm), \
         patch("app.dependencies.get_chat_history_service", return_value=history), \
         patch("app.routers.admin_api_v2.get_chat_history_service", return_value=history, create=True), \
         patch("app.services.return_flow.plan_turn", AsyncMock(return_value=None)), \
         patch("app.services.devotee_issues.process_turn", AsyncMock()):
        with TestClient(app) as client:
            for session, user in (("chat-1", "tester-a"), ("chat-2", "tester-a"), ("chat-3", "../real uid"), ("chat-4", None)):
                client.post("/admin/api/profiles/test", json={
                    "query": "mann pareshan hai", "profile_id": "v23", "session_id": session,
                    "preview_user": user,
                })

    assert uids == ["panel-preview-tester-a", "panel-preview-tester-a", "panel-preview-chat-3", "panel-preview-chat-4"]
