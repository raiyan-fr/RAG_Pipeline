"""[R-H15] The book search starts alongside the planner, behind a switch.

Why: on a verse turn the search (1.5 s p50 with HyDE) waits for the planner (1.3 s p50),
though its query needs only the message and the history. Running both together saves
about 1.3 s of the 7.0 s verse wait. A search started for a turn that turns out not to
be the verse step is thrown away (about Rs 0.02).

Contract these tests fix:
- runtime_config/chat_settings gets `early_search` per scope, default OFF in both;
  resolve_early_search(db, scope) reads it. /ws/chat reads the LIVE scope.
- Switch on, ordinary turn: retrieve starts before the planner finishes, with the
  same query as today (build_contextual_query(query, history)); a verse step gets
  the same chunks as the sequential path.
- Switch on, not the verse step: the search is cancelled, chunks == [], and
  `speculative_retrieval_wasted` is logged.
- Switch on, the search raises: chunks == [] and the turn still finishes, as today.
- No early search on the opening greeting, in a safety-flagged session, or on a
  return chat (its verse search uses a different query).
- Switch off: the sequential path, unchanged.
- ws_response_complete logs early_search=True/False.
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.routers.chat import OPEN_SIGNAL
from app.services import chat_settings_service
from app.services.chat_flow import SAFETY as SAFETY_STAGE
from app.services.retrieval import build_contextual_query
from tests.test_chat_ws import FakeChunk, FakeLLMService, _build_rag_app


# ── a tiny in-memory Firestore for runtime_config/chat_settings ───────────────

class _Snap:
    def __init__(self, data):
        self._data = data
        self.exists = data is not None

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class _DocRef:
    def __init__(self, store, key):
        self._store, self._key = store, key

    async def get(self):
        return _Snap(self._store.get(self._key))

    async def set(self, data, merge=False):
        self._store[self._key] = json.loads(json.dumps(data, default=str))


class _Collection:
    def __init__(self, store, name):
        self._store, self._name = store, name

    def document(self, doc_id):
        return _DocRef(self._store, f"{self._name}/{doc_id}")


class _FakeDB:
    def __init__(self):
        self.store: dict = {}

    def collection(self, name):
        return _Collection(self.store, name)


@pytest.fixture(autouse=True)
def _fresh_settings_cache():
    chat_settings_service._invalidate_cache()
    yield
    chat_settings_service._invalidate_cache()


# ── the flag ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_early_search_is_off_by_default_in_both_scopes():
    settings = await chat_settings_service.get_settings(_FakeDB())
    assert settings["test"]["early_search"] is False
    assert settings["live"]["early_search"] is False


@pytest.mark.asyncio
async def test_turning_early_search_on_in_test_leaves_live_off():
    db = _FakeDB()
    await chat_settings_service.update_settings(db, "test", early_search=True)
    assert await chat_settings_service.resolve_early_search(db, "test") is True
    assert await chat_settings_service.resolve_early_search(db, "live") is False


# ── /ws/chat ──────────────────────────────────────────────────────────────────

_QUERY = "meri naukri chali gayi, kuch samajh nahi aata"
_CHUNKS = [FakeChunk(text="Do your duty without attachment to the fruit.")]


class _Recorder:
    def __init__(self):
        self.events: list[dict] = []

    def __getattr__(self, _level):
        return lambda event, **kw: self.events.append({"event": event, **kw})


class _History:
    def __init__(self, history=None):
        self._history = history or []

    async def get_history(self, session_id):
        return list(self._history)

    async def add_message(self, session_id, role, content, **kwargs):
        pass


class _PlanLLM(FakeLLMService):
    """Planner takes 50 ms; records when it starts and ends."""

    def __init__(self, order, skip=None):
        super().__init__(["Main sun raha hoon."])
        self.order, self.skip, self.chunks = order, skip, None
        self.return_chat_on = None

    async def plan_v20_turn(self, query, history, **kwargs):
        self.order.append("plan_start")
        await asyncio.sleep(0.05)
        self.order.append("plan_end")
        return {"stage": "verse"}

    def retrieval_skip_reason(self, query, history, plan):
        return self.skip

    async def generate_stream(self, query, chunks, history, language, **kwargs):
        self.chunks = list(chunks)
        yield "Main sun raha hoon."


class _Search:
    def __init__(self, order, delay=0.01, fail=False):
        self.order, self.delay, self.fail = order, delay, fail
        self.queries: list[str] = []

    async def retrieve(self, query, **kwargs):
        self.order.append("search_start")
        self.queries.append(query)
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.order.append("search_cancelled")
            raise
        if self.fail:
            raise RuntimeError("knn down")
        self.order.append("search_end")
        return list(_CHUNKS)


def _turn(llm, rag, *, early: bool, query: str = _QUERY, history=None, return_plan=None) -> list[dict]:
    rec = _Recorder()
    patches = [
        patch("app.routers.chat.logger", rec),
        patch("app.routers.chat.get_retrieval_service", return_value=rag),
        patch("app.routers.chat.get_firestore_client", return_value=MagicMock()),
        patch("app.routers.chat.devotee_profile.get_profile", new_callable=AsyncMock, return_value={}),
        patch("app.routers.chat.devotee_memory.get_memory_record", new_callable=AsyncMock,
              return_value=("", None, None)),
        patch("app.services.chat_settings_service.resolve_rag_enabled", AsyncMock(return_value=True)),
        patch("app.services.chat_settings_service.resolve_early_search",
              AsyncMock(return_value=early), create=True),
    ]
    if return_plan is not None:
        llm.return_chat_on = AsyncMock(return_value=True)
        patches.append(patch("app.routers.chat.return_flow.plan_turn", AsyncMock(return_value=return_plan)))
    with _build_rag_app(llm_svc=llm, history_svc=_History(history)) as (app, _):
        for p in patches:
            p.start()
        try:
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({"query": query, "session_id": "s-1", "uid": "u-1", "god": "krishna"}))
                while json.loads(ws.receive_text())["type"] not in ("done", "error"):
                    pass
        finally:
            for p in reversed(patches):
                p.stop()
    return rec.events


def test_switch_on_starts_the_search_before_the_planner_finishes():
    order: list[str] = []
    llm, rag = _PlanLLM(order), _Search(order)
    _turn(llm, rag, early=True)
    assert order.index("search_start") < order.index("plan_end")
    assert llm.chunks and [c.text for c in llm.chunks] == [c.text for c in _CHUNKS]


def test_switch_on_searches_with_the_same_query_and_gets_the_same_chunks():
    on_order, off_order = [], []
    llm_on, rag_on = _PlanLLM(on_order), _Search(on_order)
    llm_off, rag_off = _PlanLLM(off_order), _Search(off_order)
    _turn(llm_on, rag_on, early=True)
    _turn(llm_off, rag_off, early=False)
    assert rag_on.queries == rag_off.queries == [build_contextual_query(_QUERY, [])]
    assert [c.text for c in llm_on.chunks] == [c.text for c in llm_off.chunks]


def test_switch_off_keeps_the_sequential_path():
    order: list[str] = []
    _turn(_PlanLLM(order), _Search(order), early=False)
    assert order == ["plan_start", "plan_end", "search_start", "search_end"]


def test_switch_on_not_the_verse_step_cancels_the_search_and_uses_no_chunks():
    order: list[str] = []
    llm, rag = _PlanLLM(order, skip="listen"), _Search(order, delay=0.5)
    events = _turn(llm, rag, early=True)
    assert llm.chunks == []
    assert "search_cancelled" in order and "search_end" not in order
    assert any(e["event"] == "speculative_retrieval_wasted" for e in events)


def test_switch_on_a_failed_search_falls_back_to_no_chunks():
    order: list[str] = []
    llm, rag = _PlanLLM(order), _Search(order, fail=True)
    events = _turn(llm, rag, early=True)
    assert llm.chunks == []
    assert not any(e["event"] == "ws_query_error" for e in events)
    assert any(e["event"] == "ws_response_complete" for e in events)


def test_no_early_search_on_the_opening_greeting():
    order: list[str] = []
    rag = _Search(order)
    _turn(_PlanLLM(order, skip="greeting"), rag, early=True, query=OPEN_SIGNAL)
    assert rag.queries == []


def test_no_early_search_in_a_safety_flagged_session():
    order: list[str] = []
    rag = _Search(order)
    flagged = [{"role": "user", "content": "..."}, {"role": "assistant", "content": "...", "stage": SAFETY_STAGE}]
    _turn(_PlanLLM(order, skip="listen"), rag, early=True, history=flagged)
    assert rag.queries == []


def test_no_early_search_on_a_return_chat():
    order: list[str] = []
    rag = _Search(order)
    plan = {"mode": "return", "stage": "listen", "issue_id": "i-1", "pre_read": {}}
    _turn(_PlanLLM(order, skip="listen"), rag, early=True, return_plan=plan)
    assert rag.queries == []


@pytest.mark.parametrize("early", [False, True])
def test_turn_log_says_whether_the_search_started_early(early):
    order: list[str] = []
    events = _turn(_PlanLLM(order), _Search(order), early=early)
    log = next(e for e in events if e["event"] == "ws_response_complete")
    assert log["early_search"] is early


# ── the panel can save every switch ───────────────────────────────────────────

@pytest.mark.parametrize("key", sorted(set(chat_settings_service._DEFAULTS) | {"early_search"}))
def test_panel_can_save_every_switch(key):
    # The panel lists whatever GET returns; a key PUT silently drops would look
    # saved and do nothing.
    from tests.test_prompt_test_endpoint import _make_app

    app = _make_app()
    update = AsyncMock(return_value={"test": {}, "live": {}})
    with patch("app.services.chat_settings_service.update_settings", update), \
         patch("app.routers.admin_api_v2._resolve_identity", new_callable=AsyncMock,
               return_value={"kind": "api_key", "name": "test"}):
        with TestClient(app) as client:
            r = client.put("/admin/api/chat-settings", json={"scope": "test", key: True})
    assert r.status_code == 200
    assert update.await_args.args[1] == "test"
    assert update.await_args.kwargs.get(key) is True
