"""[R-H11] Every chat turn logs where its time went, and what the verse check found.

Why: Phase 17 judges every change on speed as well as quality. Today the
`ws_response_complete` line has pre_llm_ms / ttft_ms / llm_ms only, so the 11-17 Nov
split (planner 1.3 s, search 1.5 s of which HyDE 1.1 s, retry +3 s on 39% of verse
replies) had to be pieced together from other log lines.

Contract these tests fix:
- RetrievalService.retrieve(..., stats={}) fills stats["hyde"] ("ok" | "failed" | "off")
  and stats["hyde_ms"]; callers that pass no stats are unchanged.
- generate_stream sets stage_result["verse_retried"] (a second model call ran) and
  stage_result["verse_check"] ("verified" | "unverifiable" | "failed" | "none") on a
  held verse reply. Non-verse turns leave both unset.
- /ws/chat logs plan_ms, retrieval_ms, hyde, hyde_ms, verse_retried, verse_check on
  `ws_response_complete`. A skipped search logs retrieval_ms=0 and no hyde.
- No log line of a turn carries the person's message or the reply text.
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.services import chat_flow
from tests.test_chat_ws import FakeChunk, FakeLLMService, _build_rag_app
from tests.test_deity_mappings import _make_chunk_doc, _make_retrieval_svc
from tests.test_llm_router import FakeProvider, _service
from tests.test_v20_verse_promise import _PRESENCE_HIST
from tests.test_v22 import _GITA_247, _REPLY_WITH_VERSE, _TwoTries, _chunk


# ── retrieval reports HyDE ────────────────────────────────────────────────────

def _svc(corpus_god: str):
    svc = _make_retrieval_svc(MagicMock())
    svc._resolve_deity_mapping = AsyncMock(return_value=(corpus_god, []))

    async def _knn(query_embedding, god, book=None):
        return [_make_chunk_doc(0, god=god)]

    svc._knn_query = _knn
    return svc


@pytest.mark.asyncio
async def test_retrieve_reports_hyde_time_for_a_hyde_god():
    svc = _svc("krishna")

    async def _slow_hyde(query, deity, scripture):
        await asyncio.sleep(0.05)
        return "a passage about duty"

    svc._hyde = _slow_hyde
    stats: dict = {}
    chunks = await svc.retrieve("naukri chali gayi", god="krishna", stats=stats)
    assert chunks
    assert stats["hyde"] == "ok"
    assert stats["hyde_ms"] >= 45


@pytest.mark.asyncio
async def test_retrieve_reports_hyde_off_for_other_gods():
    svc = _svc("kali")
    svc._hyde = AsyncMock(side_effect=AssertionError("HyDE must not run for kali"))
    stats: dict = {}
    await svc.retrieve("darr lagta hai", god="kali", stats=stats)
    assert stats["hyde"] == "off"
    assert stats["hyde_ms"] == 0


@pytest.mark.asyncio
async def test_retrieve_reports_a_failed_hyde_and_still_searches():
    svc = _svc("krishna")
    svc._hyde = AsyncMock(side_effect=TimeoutError("HyDE"))
    stats: dict = {}
    chunks = await svc.retrieve("naukri chali gayi", god="krishna", stats=stats)
    assert chunks                      # raw query fallback, as today
    assert stats["hyde"] == "failed"


# ── stage_result carries the verse check outcome ─────────────────────────────

async def _verse_turn(provider, chunks, stage_result):
    svc = _service([provider], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: chat_flow.C_VERSE
    try:
        return "".join([d async for d in svc.generate_stream(
            "main bahut pareshaan hoon", chunks, _PRESENCE_HIST, "en",
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="v22", god="krishna",
            stage_result=stage_result)])
    finally:
        chat_flow.decide_v20_stage = orig


_MEMORY_VERSE = _REPLY_WITH_VERSE.format(sanskrit="अहमेव परं ब्रह्म अहमेव परं तपः")
_PASSAGE_VERSE = _REPLY_WITH_VERSE.format(sanskrit="कर्मण्येवाधिकारस्ते मा फलेषु कदाचन")


class _OneReply(FakeProvider):
    def __init__(self, text: str) -> None:
        super().__init__("gemini")
        self._text = text

    async def stream(self, **kwargs):
        self.calls += 1
        yield self._text


@pytest.mark.asyncio
async def test_verse_found_first_time():
    sr: dict = {}
    await _verse_turn(_TwoTries(_PASSAGE_VERSE, _MEMORY_VERSE), [_chunk(_GITA_247)], sr)
    assert sr["verse_retried"] is False
    assert sr["verse_check"] == "verified"


@pytest.mark.asyncio
async def test_verse_from_memory_fixed_by_the_retry():
    sr: dict = {}
    await _verse_turn(_TwoTries(_MEMORY_VERSE, _PASSAGE_VERSE), [_chunk(_GITA_247)], sr)
    assert sr["verse_retried"] is True
    assert sr["verse_check"] == "verified"


@pytest.mark.asyncio
async def test_verse_from_memory_both_times_is_logged_as_failed():
    sr: dict = {}
    await _verse_turn(_TwoTries(_MEMORY_VERSE, _MEMORY_VERSE), [_chunk(_GITA_247)], sr)
    assert sr["verse_retried"] is True
    assert sr["verse_check"] == "failed"


@pytest.mark.asyncio
async def test_sanskrit_against_translation_only_passages_is_unverifiable():
    # Krishna's case on 77 of 141 verse turns: the passages carry no Sanskrit at all.
    sr: dict = {}
    english = _chunk("You have a right to your work alone, never to its fruits.")
    await _verse_turn(_TwoTries(_MEMORY_VERSE, _PASSAGE_VERSE), [english], sr)
    assert sr["verse_retried"] is False
    assert sr["verse_check"] == "unverifiable"


@pytest.mark.asyncio
async def test_verse_step_without_a_verse_block_is_none():
    sr: dict = {}
    await _verse_turn(_OneReply("Main tumhare saath hoon.\n\nKya hua?"), [_chunk(_GITA_247)], sr)
    assert sr["verse_retried"] is False
    assert sr["verse_check"] == "none"


# ── /ws/chat logs the split ───────────────────────────────────────────────────

_QUERY = "meri naukri chali gayi aur ghar mein roz jhagda hota hai"
_REPLY = "Beta, main tumhare saath hoon, har pal tumhare saath."


class _Recorder:
    def __init__(self):
        self.events: list[dict] = []

    def __getattr__(self, _level):
        return lambda event, **kw: self.events.append({"event": event, **kw})


class _TimedLLM(FakeLLMService):
    def __init__(self, skip=None, stage=None):
        super().__init__([_REPLY])
        self.skip, self.stage = skip, stage or {}

    async def plan_v20_turn(self, query, history, **kwargs):
        await asyncio.sleep(0.05)
        return {"stage": "verse"}

    def retrieval_skip_reason(self, query, history, plan):
        return self.skip

    async def generate_stream(self, query, chunks, history, language, **kwargs):
        if kwargs.get("stage_result") is not None:
            kwargs["stage_result"].update(self.stage)
        yield _REPLY


class _History:
    """Like the shared fake, but takes the source_ids a turn with passages saves."""

    async def get_history(self, session_id):
        return []

    async def add_message(self, session_id, role, content, **kwargs):
        pass


class _TimedRetrieval:
    def __init__(self):
        self.queries: list[str] = []

    async def retrieve(self, query, **kwargs):
        self.queries.append(query)
        await asyncio.sleep(0.03)
        if kwargs.get("stats") is not None:
            kwargs["stats"].update(hyde="ok", hyde_ms=21)
        return [FakeChunk()]


def _turn(llm, rag) -> list[dict]:
    rec = _Recorder()
    with _build_rag_app(llm_svc=llm, history_svc=_History()) as (app, _), \
         patch("app.routers.chat.logger", rec), \
         patch("app.routers.chat.get_retrieval_service", return_value=rag), \
         patch("app.routers.chat.get_firestore_client", return_value=MagicMock()), \
         patch("app.routers.chat.devotee_profile.get_profile", new_callable=AsyncMock, return_value={}), \
         patch("app.routers.chat.devotee_memory.get_memory_record", new_callable=AsyncMock,
               return_value=("", None, None)), \
         patch("app.services.chat_settings_service.resolve_rag_enabled", AsyncMock(return_value=True)):
        client = TestClient(app)
        with client.websocket_connect("/ws/chat") as ws:
            ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
            ws.send_text(json.dumps({"query": _QUERY, "session_id": "s-1", "uid": "u-1", "god": "krishna"}))
            while json.loads(ws.receive_text())["type"] != "done":
                pass
    return rec.events


def _complete(events) -> dict:
    return next(e for e in events if e["event"] == "ws_response_complete")


def test_turn_log_carries_the_step_timings_and_verse_outcome():
    llm = _TimedLLM(stage={"verse_retried": True, "verse_check": "failed"})
    log = _complete(_turn(llm, _TimedRetrieval()))
    assert log["plan_ms"] >= 45
    assert log["retrieval_ms"] >= 25
    assert log["hyde"] == "ok" and log["hyde_ms"] == 21
    assert log["verse_retried"] is True
    assert log["verse_check"] == "failed"


def test_a_skipped_search_logs_zero_search_time():
    rag = _TimedRetrieval()
    log = _complete(_turn(_TimedLLM(skip="listen"), rag))
    assert rag.queries == []
    assert log["retrieval_ms"] == 0
    assert log.get("hyde") is None
    assert log.get("verse_check") is None


def test_no_turn_log_carries_the_message_or_the_reply():
    # Guard (passes today): the new fields are numbers and labels, never text.
    events = _turn(_TimedLLM(stage={"verse_retried": False, "verse_check": "verified"}), _TimedRetrieval())
    for e in events:
        for v in e.values():
            if isinstance(v, str):
                assert _QUERY not in v and _REPLY not in v, e["event"]
                assert "naukri" not in v and "har pal" not in v, e["event"]
