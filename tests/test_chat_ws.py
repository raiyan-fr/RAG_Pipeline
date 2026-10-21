"""
Tests for the RAG engine WebSocket chat endpoint (app/routes/chat.py)

Covers:
  - WebSocket auth handshake (valid key, invalid key, missing auth)
  - Query-response flow (token streaming, sources, done)
  - Missing fields in query
  - Error handling during query processing
  - History persistence
"""

import pytest
import json
from contextlib import contextmanager
from unittest.mock import patch, AsyncMock, MagicMock
from fastapi import FastAPI
from fastapi.testclient import TestClient


# ─── Fake services ───────────────────────────────────────────────────────────

class FakeChunk:
    def __init__(self, chunk_id="c1", text="Sample text", language="en", metadata=None):
        self.chunk_id = chunk_id
        self.text = text
        self.language = language
        self.metadata = metadata or {"title": "Scripture"}


class FakeRetrievalService:
    def __init__(self, chunks=None):
        self._chunks = chunks or [FakeChunk()]

    async def retrieve(self, query, **kwargs):
        return self._chunks


class FakeLLMService:
    def __init__(self, tokens=None):
        self._tokens = tokens or ["Hello ", "from ", "the divine."]

    async def generate_stream(self, query, chunks, history, language, **kwargs):
        for t in self._tokens:
            yield t

    async def generate_suggestions(self, query, answer, language="en"):
        return []


class FakeChatHistoryService:
    def __init__(self):
        self.messages = []

    async def get_history(self, session_id):
        return []

    async def add_message(self, session_id, role, content, stage=None):
        self.messages.append(
            {"session_id": session_id, "role": role, "content": content, "stage": stage}
        )


# ─── App factory ─────────────────────────────────────────────────────────────

@contextmanager
def _build_rag_app(
    retrieval_svc=None,
    llm_svc=None,
    history_svc=None,
    auth_valid=True,
):
    """Build a FastAPI app with the RAG WebSocket router and mocked deps."""
    from app.routers.chat import router

    app = FastAPI()
    app.include_router(router)

    # LLM-DIRECT MODE: retrieval is disabled in the chat path, so the router no
    # longer imports or calls get_retrieval_service. The retrieval_svc arg is
    # accepted for backward compatibility with existing callers but ignored.
    _ = retrieval_svc
    _llm = llm_svc or FakeLLMService()
    _history = history_svc or FakeChatHistoryService()

    with patch("app.routers.chat.get_llm_service", return_value=_llm), \
         patch("app.routers.chat.get_chat_history_service", return_value=_history), \
         patch("app.routers.chat.validate_ws_api_key", new_callable=AsyncMock, return_value=auth_valid):
        yield app, _history


# ═════════════════════════════════════════════════════════════════════════════
# Auth handshake tests
# ═════════════════════════════════════════════════════════════════════════════

class TestWSAuth:

    def test_missing_auth_message(self):
        """First message must be type=auth."""
        with _build_rag_app() as (app, _):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "query", "query": "hello"}))
                resp = json.loads(ws.receive_text())
                assert resp["type"] == "error"
                assert "auth" in resp["message"].lower()

    def test_invalid_api_key(self):
        with _build_rag_app(auth_valid=False) as (app, _):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "bad-key"}))
                resp = json.loads(ws.receive_text())
                assert resp["type"] == "error"
                assert "invalid" in resp["message"].lower()

    def test_auth_without_api_key_field(self):
        with _build_rag_app() as (app, _):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth"}))  # no api_key
                resp = json.loads(ws.receive_text())
                assert resp["type"] == "error"


# ═════════════════════════════════════════════════════════════════════════════
# Query flow tests
# ═════════════════════════════════════════════════════════════════════════════

class TestWSQueryFlow:

    def test_full_query_response_cycle(self):
        """Auth → query → tokens → sources → done."""
        history_svc = FakeChatHistoryService()

        with _build_rag_app(history_svc=history_svc) as (app, _):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                # Auth
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))

                # Query
                ws.send_text(json.dumps({
                    "query": "What is dharma?",
                    "session_id": "sess-1",
                    "language": "en",
                    "uid": "uid-1",
                }))

                messages = []
                while True:
                    raw = ws.receive_text()
                    msg = json.loads(raw)
                    messages.append(msg)
                    if msg["type"] in ("done", "error"):
                        break

                # Should have tokens, sources, done
                types = [m["type"] for m in messages]
                assert "token" in types
                assert "sources" in types
                assert "done" in types

                # Reconstruct full reply
                full_reply = "".join(
                    m["content"] for m in messages if m["type"] == "token"
                )
                assert full_reply == "Hello from the divine."

    def test_missing_query_field(self):
        with _build_rag_app() as (app, _):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({"session_id": "sess-1"}))  # no query
                resp = json.loads(ws.receive_text())
                assert resp["type"] == "error"
                assert "required" in resp["message"].lower()

    def test_missing_session_id(self):
        with _build_rag_app() as (app, _):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({"query": "hello"}))  # no session_id
                resp = json.loads(ws.receive_text())
                assert resp["type"] == "error"

    def test_invalid_json_in_query(self):
        with _build_rag_app() as (app, _):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text("not-valid-json{{")
                resp = json.loads(ws.receive_text())
                assert resp["type"] == "error"
                assert "json" in resp["message"].lower()


# ═════════════════════════════════════════════════════════════════════════════
# History persistence
# ═════════════════════════════════════════════════════════════════════════════

class TestWSHistoryPersistence:

    def test_messages_saved_to_history(self):
        history_svc = FakeChatHistoryService()

        with _build_rag_app(history_svc=history_svc) as (app, hist):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({
                    "query": "Tell me about Krishna",
                    "session_id": "sess-2",
                    "uid": "uid-2",
                }))

                # Drain messages
                while True:
                    msg = json.loads(ws.receive_text())
                    if msg["type"] == "done":
                        break

            # Check history was saved
            assert len(hist.messages) == 2
            assert hist.messages[0]["role"] == "user"
            assert hist.messages[0]["content"] == "Tell me about Krishna"
            assert hist.messages[1]["role"] == "assistant"
            assert hist.messages[1]["content"] == "Hello from the divine."


# ═════════════════════════════════════════════════════════════════════════════
# Sources extraction
# ═════════════════════════════════════════════════════════════════════════════

class TestWSSources:

    def test_sources_frame_is_empty_in_llm_direct_mode(self):
        """LLM-DIRECT MODE: retrieval is disabled, so the sources frame is still
        emitted (protocol unchanged) but always carries an empty list."""
        with _build_rag_app() as (app, _):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({
                    "query": "What is dharma?",
                    "session_id": "sess-3",
                    "uid": "uid-3",
                }))

                sources_msg = None
                while True:
                    msg = json.loads(ws.receive_text())
                    if msg["type"] == "sources":
                        sources_msg = msg
                    if msg["type"] == "done":
                        break

                assert sources_msg is not None
                assert sources_msg["sources"] == []

# ═════════════════════════════════════════════════════════════════════════════
# Puja intent detection and retrieval
# ═════════════════════════════════════════════════════════════════════════════

class TestWSPoojaIntentDetection:
    """Test puja direct and indirect intent handling in WebSocket chat."""

    def test_direct_puja_query_includes_puja_hint_in_flow(self):
        """Direct puja queries trigger puja hint generation."""
        # The chat should detect direct puja intent and adjust retrieval/prompting
        # For integration testing, we verify the flow doesn't crash and returns tokens
        chunks = [
            FakeChunk("c1", "Rudrabhishek vidhi: do abhishek in morning", "hi",
                     {"title": "Rudrabhishek Guide", "book": "rudrabhishek_guide"}),
        ]

        with _build_rag_app(retrieval_svc=FakeRetrievalService(chunks)) as (app, _):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({
                    "query": "Kaun si pooja karun?",
                    "session_id": "sess-puja-1",
                    "uid": "uid-puja",
                }))

                tokens = []
                done_received = False
                while True:
                    msg = json.loads(ws.receive_text())
                    if msg["type"] == "token":
                        tokens.append(msg["content"])
                    if msg["type"] == "done":
                        done_received = True
                        break

                assert done_received
                assert len(tokens) > 0


                # Tokens are returned without crashing — the LLM sees puja context

    def test_indirect_puja_trigger_includes_nudge_in_flow(self):
        """Indirect puja triggers (life problems) add nudge to closing."""
        chunks = [
            FakeChunk("c1", "Rudrabhishek is powerful remedy", "hi",
                     {"title": "Remedies", "book": "remedies_guide"}),
        ]

        with _build_rag_app(retrieval_svc=FakeRetrievalService(chunks)) as (app, _):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({
                    "query": "Meri naukri nahi lag rahi, kya karun?",
                    "session_id": "sess-puja-2",
                    "uid": "uid-puja-2",
                }))

                tokens = []
                done_received = False
                while True:
                    msg = json.loads(ws.receive_text())
                    if msg["type"] == "token":
                        tokens.append(msg["content"])
                    if msg["type"] == "done":
                        done_received = True
                        break

                assert done_received
                assert len(tokens) > 0
                # Indirect triggers also flow through without crashing

    def test_non_puja_query_unaffected_by_puja_logic(self):
        """Regular non-puja queries work normally without puja processing."""
        chunks = [
            FakeChunk("c1", "Bhagavad Gita teaches dharma", "en",
                     {"title": "Bhagavad Gita"}),
        ]

        with _build_rag_app(retrieval_svc=FakeRetrievalService(chunks)) as (app, _):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({
                    "query": "What is dharma?",
                    "session_id": "sess-dharma",
                    "uid": "uid-dharma",
                }))

                tokens = []
                done_received = False
                while True:
                    msg = json.loads(ws.receive_text())
                    if msg["type"] == "token":
                        tokens.append(msg["content"])
                    if msg["type"] == "done":
                        done_received = True
                        break

                assert done_received
                assert len(tokens) > 0


class TestWSGodSpeaksFirst:
    """V22 (Aryaman 2026-10-10): when a chat opens the app sends "__open__"; the god
    answers with its locked greeting, and the signal is never saved as a user message."""

    def test_open_signal_is_not_saved_as_a_user_message(self):
        history_svc = FakeChatHistoryService()
        seen = {}

        class _LLM(FakeLLMService):
            async def generate_stream(self, query, chunks, history, language, **kwargs):
                seen["query"] = query
                yield "Aa gaye Ravi? Main raah dekh raha tha."

        with _build_rag_app(history_svc=history_svc, llm_svc=_LLM()) as (app, hist):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({"query": "__open__", "session_id": "s-open", "uid": "u-1"}))
                while True:
                    msg = json.loads(ws.receive_text())
                    if msg["type"] == "done":
                        break

        assert seen["query"] == "namaste"
        assert [m["role"] for m in hist.messages] == ["assistant"]


class TestWSMemoryUpdatesFinishInsideTheTurn:
    """RG-H160: rag-engine bills CPU per request, so a turn's devotee-memory update
    must finish before the turn ends (while the server still holds the socket),
    not as fire-and-forget work after it."""

    def test_next_message_waits_for_the_previous_memory_update(self):
        import asyncio
        import time
        events = []

        class _LLM(FakeLLMService):
            async def generate_stream(self, query, chunks, history, language, **kwargs):
                events.append(("reply", query, time.monotonic()))
                kwargs["stage_result"]["memory"] = True
                yield "Main sun raha hoon."

            async def summarize_memory_note(self, system_prompt, user_text):
                return ""

        async def slow_update(*args, **kwargs):
            await asyncio.sleep(0.3)
            events.append(("memory_saved", None, time.monotonic()))

        with _build_rag_app(llm_svc=_LLM()) as (app, _), \
             patch("app.routers.chat.get_retrieval_service", return_value=FakeRetrievalService([])), \
             patch("app.routers.chat.get_firestore_client", return_value=MagicMock()), \
             patch("app.routers.chat.devotee_profile.get_profile", new_callable=AsyncMock, return_value={}), \
             patch("app.routers.chat.devotee_profile.update_facts", new_callable=AsyncMock), \
             patch("app.routers.chat.devotee_memory.get_memory_record", new_callable=AsyncMock,
                   return_value=("", None, None)), \
             patch("app.routers.chat.devotee_memory.start_session", new_callable=AsyncMock), \
             patch("app.routers.chat.devotee_memory.should_update", return_value=True), \
             patch("app.routers.chat.devotee_memory.update_memory", side_effect=slow_update):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                for q in ("meri naukri chali gayi", "ab kya karun"):
                    ws.send_text(json.dumps({"query": q, "session_id": "s-mem", "uid": "u-mem",
                                             "god": "krishna"}))
                    while json.loads(ws.receive_text())["type"] != "done":
                        pass

        kinds = [e[0] for e in events]
        # reply 1 → its memory update lands → only then reply 2 starts
        assert kinds[:3] == ["reply", "memory_saved", "reply"]
