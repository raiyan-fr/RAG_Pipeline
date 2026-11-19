"""[R-M20] Record the passage the god actually quoted, not all 5 that were sent.

Why: every god message saves `source_ids` = all passages sent with the reply (chat.py),
so nothing knows which one the verse came from. R-H21 (skip verses this person was
already given) needs exactly that: only the QUOTED passage counts as given.

Contract these tests fix:
- verse_check.check_reply's report gets `quoted_index`: the index (into `passages`) of
  the passage that holds the first verse block found; None when no block was found in
  any passage (a memory quote, Sanskrit the passages cannot show, or no verse at all).
  The checked text does not change.
- generate_stream sets stage_result["quoted_chunk_id"] to that passage's chunk_id, on the
  held verse reply (and after a retry) and on the streamed one (R-H18); unset otherwise.
- ChatHistoryService.add_message(..., quoted_ids=[...]) stores `quoted_ids` on the
  message, only when given (old rows and quote-less replies stay as they are).
- /ws/chat saves quoted_ids=[stage_result["quoted_chunk_id"]] on the god message, next to
  the unchanged source_ids (V25 return_flow still reads source_ids).
No reply text changes and no switch: this only records data.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.models.document import DocumentChunk
from app.services import chat_flow, verse_check
from app.services.chat_history import ChatHistoryService
from tests.test_chat_ws import FakeLLMService, _build_rag_app
from tests.test_early_search import _Recorder
from tests.test_llm_router import FakeProvider, _service
from tests.test_v20_verse_promise import _PRESENCE_HIST
from tests.test_v22 import _GITA_247, _REPLY_WITH_VERSE

_GITA_248 = "योगस्थः कुरु कर्माणि सङ्गं त्यक्त्वा धनञ्जय। सिद्ध्यसिद्ध्योः समो भूत्वा समत्वं योग उच्यते॥"
_GITA_65 = "उद्धरेदात्मनात्मानं नात्मानमवसादयेत्। आत्मैव ह्यात्मनो बन्धुरात्मैव रिपुरात्मनः॥"
_PASSAGES = [_GITA_248, _GITA_247, _GITA_65]          # 2.47 is passage 2 of 3
_QUOTES_247 = _REPLY_WITH_VERSE.format(sanskrit="कर्मण्येवाधिकारस्ते मा फलेषु कदाचन")
_FROM_MEMORY = _REPLY_WITH_VERSE.format(sanskrit="अहमेव परं ब्रह्म अहमेव परं तपः")


def _chunks() -> list[DocumentChunk]:
    return [DocumentChunk(chunk_id=f"gita:2:{i}", doc_id="d1", text=t, language="sa",
                          chunk_index=i, char_start=0, char_end=len(t),
                          metadata={"title": "Bhagavad Gita"})
            for i, t in enumerate(_PASSAGES)]


# ── verse_check reports which passage matched ─────────────────────────────────

def test_reply_quoting_passage_2_of_3_reports_index_1():
    out, report = verse_check.check_reply(_QUOTES_247, _PASSAGES)
    assert report["quoted_index"] == 1
    assert out == _QUOTES_247                                   # text unchanged


def test_memory_quote_reports_none():
    _, report = verse_check.check_reply(_FROM_MEMORY, _PASSAGES)
    assert report["quoted_index"] is None


def test_sanskrit_the_passages_cannot_show_reports_none():
    _, report = verse_check.check_reply(_QUOTES_247, ["You have a right to your work, never to its fruits."])
    assert report["unverifiable"] == 1
    assert report["quoted_index"] is None


def test_no_verse_reports_none():
    _, report = verse_check.check_reply("I am with you.\n\nWhat happened today?", _PASSAGES)
    assert report.get("quoted_index") is None


# ── generate_stream puts the quoted chunk id in stage_result ──────────────────

class _Tries(FakeProvider):
    """Returns the scripted replies in order, one per model call, line by line."""

    def __init__(self, *texts: str) -> None:
        super().__init__("gemini")
        self.texts = list(texts)

    async def stream(self, *, system_prompt, messages, reasoning_effort="low", model=None, cache=False):
        text = self.texts[min(self.calls, len(self.texts) - 1)]
        self.calls += 1
        for ln in text.split("\n"):
            yield ln + "\n"


async def _verse_turn(provider, **kwargs) -> dict:
    svc = _service([provider], glm_languages=())
    sr: dict = {}
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: chat_flow.C_VERSE
    try:
        async for _ in svc.generate_stream(
                "main bahut pareshaan hoon", _chunks(), _PRESENCE_HIST, "en",
                system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
                greeting_template_override="GREET: {query}", flow_profile_id="v22", god="krishna",
                stage_result=sr, **kwargs):
            pass
    finally:
        chat_flow.decide_v20_stage = orig
    return sr


@pytest.mark.asyncio
async def test_held_verse_reply_records_the_quoted_chunk():
    sr = await _verse_turn(_Tries(_QUOTES_247))
    assert sr["verse_check"] == "verified"
    assert sr["quoted_chunk_id"] == "gita:2:1"


@pytest.mark.asyncio
async def test_held_memory_quote_records_nothing():
    sr = await _verse_turn(_Tries(_FROM_MEMORY))
    assert sr["verse_check"] == "failed"
    assert sr.get("quoted_chunk_id") is None


@pytest.mark.asyncio
async def test_retry_that_lands_records_the_retried_quote():
    p = _Tries(_FROM_MEMORY, _QUOTES_247)
    sr = await _verse_turn(p, verse_retry=True)
    assert p.calls == 2
    assert sr["quoted_chunk_id"] == "gita:2:1"


@pytest.mark.asyncio
async def test_streamed_verse_reply_records_the_quoted_chunk():
    sr = await _verse_turn(_Tries(_QUOTES_247), verse_stream=True)
    assert sr["verse_streamed"] is True
    assert sr["quoted_chunk_id"] == "gita:2:1"


@pytest.mark.asyncio
async def test_streamed_memory_quote_records_nothing():
    sr = await _verse_turn(_Tries(_FROM_MEMORY), verse_stream=True)
    assert sr.get("quoted_chunk_id") is None


# ── chat history stores quoted_ids only when given ────────────────────────────

class _Collection:
    def __init__(self):
        self.added: list[dict] = []

    def document(self, _id):
        return self

    def collection(self, _name):
        return self

    async def add(self, doc):
        self.added.append(doc)


def _history_db():
    col = _Collection()
    db = MagicMock()
    db.collection.return_value = col
    return db, col


@pytest.mark.asyncio
async def test_history_stores_quoted_ids_when_given():
    db, col = _history_db()
    await ChatHistoryService(db).add_message("s-1", "assistant", "reply", stage="verse",
                                             source_ids=["a", "b"], quoted_ids=["b"])
    assert col.added[0]["quoted_ids"] == ["b"]
    assert col.added[0]["source_ids"] == ["a", "b"]


@pytest.mark.asyncio
async def test_history_has_no_quoted_ids_field_without_one():
    db, col = _history_db()
    await ChatHistoryService(db).add_message("s-1", "assistant", "reply", source_ids=["a"])
    assert "quoted_ids" not in col.added[0]


# ── /ws/chat saves it on the god message ──────────────────────────────────────

class _Search:
    async def retrieve(self, query, **kwargs):
        return _chunks()


class _History:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def get_history(self, session_id):
        return []

    async def add_message(self, session_id, role, content, **kwargs):
        self.calls.append((role, kwargs))


class _QuotingLLM(FakeLLMService):
    def __init__(self, quoted):
        super().__init__(["Main sun raha hoon."])
        self.quoted = quoted

    async def plan_v20_turn(self, query, history, **kwargs):
        return {"stage": "verse"}

    def retrieval_skip_reason(self, query, history, plan):
        return None

    async def generate_stream(self, query, chunks, history, language, **kwargs):
        if self.quoted:
            kwargs["stage_result"]["quoted_chunk_id"] = self.quoted
        yield "Main sun raha hoon."


def _ws_turn(quoted):
    history = _History()
    patches = [
        patch("app.routers.chat.logger", _Recorder()),
        patch("app.routers.chat.get_retrieval_service", return_value=_Search()),
        patch("app.routers.chat.get_firestore_client", return_value=MagicMock()),
        patch("app.routers.chat.devotee_profile.get_profile", new_callable=AsyncMock, return_value={}),
        patch("app.routers.chat.devotee_memory.get_memory_record", new_callable=AsyncMock,
              return_value=("", None, None)),
        patch("app.services.chat_settings_service.resolve_rag_enabled", AsyncMock(return_value=True)),
        patch("app.services.chat_settings_service.resolve_early_search", AsyncMock(return_value=False)),
        patch("app.services.chat_settings_service.resolve_verse_books", AsyncMock(return_value=False)),
        patch("app.services.chat_settings_service.resolve_verse_stream", AsyncMock(return_value=False)),
    ]
    with _build_rag_app(llm_svc=_QuotingLLM(quoted), history_svc=history) as (app, _):
        for p in patches:
            p.start()
        try:
            with TestClient(app).websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({"query": "kaam mein mann nahi lagta", "session_id": "s-1",
                                         "uid": "u-1", "god": "krishna"}))
                while json.loads(ws.receive_text())["type"] not in ("done", "error"):
                    pass
        finally:
            for p in reversed(patches):
                p.stop()
    return next(kw for role, kw in history.calls if role == "assistant")


def test_ws_chat_saves_the_quoted_id_beside_all_source_ids():
    saved = _ws_turn("gita:2:1")
    assert saved["quoted_ids"] == ["gita:2:1"]
    assert saved["source_ids"] == ["gita:2:0", "gita:2:1", "gita:2:2"]


def test_ws_chat_saves_no_quoted_ids_when_nothing_was_quoted():
    saved = _ws_turn(None)
    assert not saved.get("quoted_ids")
    assert saved["source_ids"] == ["gita:2:0", "gita:2:1", "gita:2:2"]
