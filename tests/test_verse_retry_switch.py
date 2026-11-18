"""[R-H14] The verse retry becomes a panel switch, off for real users.

Why: in live logs 11-17 Nov 2026 the verse check failed on 70 of 181 verse replies; the
retry (a second full model call) fixed the verse once, and the other 69 showed the first
reply anyway. Those replies waited 9.5 s instead of 6.1 s before the first words.

Contract these tests fix:
- runtime_config/chat_settings gets a `verse_retry` flag per scope, default OFF in both.
- Saving one scope never changes the other (checked for every flag, not just this one).
- generate_stream(verse_retry=False) makes ONE model call and keeps the reply as written;
  its default stays True, so tests/test_v22.py (retry on) still describes the old path.
- /ws/chat passes the LIVE switch, the panel preview passes the TEST switch.
- PUT /admin/api/chat-settings accepts `verse_retry`.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.services import chat_flow, chat_settings_service
from tests.test_chat_ws import FakeLLMService, FakeRetrievalService, _build_rag_app
from tests.test_llm_router import _service
from tests.test_prompt_test_endpoint import _make_app, _mock_llm, _mock_retrieval
from tests.test_v20_verse_promise import _PRESENCE_HIST
from tests.test_v22 import _REPLY_WITH_VERSE, _TwoTries, _chunk, _GITA_247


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
    def __init__(self, store=None):
        self.store = store if store is not None else {}

    def collection(self, name):
        return _Collection(self.store, name)


@pytest.fixture(autouse=True)
def _fresh_settings_cache():
    chat_settings_service._invalidate_cache()
    yield
    chat_settings_service._invalidate_cache()


# ── the flag ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_verse_retry_is_off_by_default_in_both_scopes():
    settings = await chat_settings_service.get_settings(_FakeDB())
    assert settings["test"]["verse_retry"] is False
    assert settings["live"]["verse_retry"] is False


@pytest.mark.asyncio
async def test_turning_verse_retry_on_in_test_leaves_live_off():
    db = _FakeDB()
    out = await chat_settings_service.update_settings(db, "test", verse_retry=True)
    assert out["test"]["verse_retry"] is True
    assert out["live"]["verse_retry"] is False


@pytest.mark.asyncio
async def test_saving_the_test_scope_never_changes_any_live_flag():
    db = _FakeDB()
    # Live starts as the opposite of every default, so a reset to defaults would show.
    live = {k: not v for k, v in chat_settings_service._DEFAULTS.items()}
    await db.collection("runtime_config").document("chat_settings").set({"live": live})
    for key in chat_settings_service._DEFAULTS:
        await chat_settings_service.update_settings(db, "test", **{key: True})
        await chat_settings_service.update_settings(db, "test", **{key: False})
    after = await chat_settings_service.get_settings(db)
    assert after["live"] == live


@pytest.mark.asyncio
async def test_resolve_verse_retry_reads_its_own_scope():
    db = _FakeDB()
    await chat_settings_service.update_settings(db, "test", verse_retry=True)
    assert await chat_settings_service.resolve_verse_retry(db, "test") is True
    assert await chat_settings_service.resolve_verse_retry(db, "live") is False


# ── generate_stream: one model call when the switch is off ───────────────────

async def _verse_turn(provider, **kwargs):
    svc = _service([provider], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: chat_flow.C_VERSE
    try:
        return "".join([d async for d in svc.generate_stream(
            "main bahut pareshaan hoon", [_chunk(_GITA_247)], _PRESENCE_HIST, "en",
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="v22", god="krishna",
            **kwargs)])
    finally:
        chat_flow.decide_v20_stage = orig


_MEMORY_VERSE = _REPLY_WITH_VERSE.format(sanskrit="अहमेव परं ब्रह्म अहमेव परं तपः")
_PASSAGE_VERSE = _REPLY_WITH_VERSE.format(sanskrit="कर्मण्येवाधिकारस्ते मा फलेषु कदाचन")


@pytest.mark.asyncio
async def test_switch_off_makes_one_model_call_and_keeps_the_reply_as_written():
    p = _TwoTries(_MEMORY_VERSE, _PASSAGE_VERSE)
    out = await _verse_turn(p, verse_retry=False)
    assert p.calls == 1
    assert "अहमेव परं ब्रह्म" in out          # the first reply, exactly what 69 of 70 users saw
    assert "कर्मण्येवाधिकारस्ते" not in out
    assert "NOT IN THE CONTEXT PASSAGES" not in p.last_messages[-1]["content"]


@pytest.mark.asyncio
async def test_switch_on_still_retries():
    p = _TwoTries(_MEMORY_VERSE, _PASSAGE_VERSE)
    out = await _verse_turn(p, verse_retry=True)
    assert p.calls == 2
    assert "कर्मण्येवाधिकारस्ते" in out


@pytest.mark.asyncio
async def test_switch_off_changes_nothing_when_the_verse_is_found():
    p = _TwoTries(_PASSAGE_VERSE, _MEMORY_VERSE)
    off = await _verse_turn(p, verse_retry=False)
    p_on = _TwoTries(_PASSAGE_VERSE, _MEMORY_VERSE)
    on = await _verse_turn(p_on, verse_retry=True)
    assert p.calls == p_on.calls == 1
    assert off == on


# ── the routes pass their own scope's switch ─────────────────────────────────

class _CapturingLLM(FakeLLMService):
    def __init__(self):
        super().__init__()
        self.kwargs: dict = {}

    async def generate_stream(self, query, chunks, history, language, **kwargs):
        self.kwargs = kwargs
        yield "Main sun raha hoon."


def _ws_turn(llm, resolve):
    with _build_rag_app(llm_svc=llm) as (app, _), \
         patch("app.routers.chat.get_retrieval_service", return_value=FakeRetrievalService([])), \
         patch("app.routers.chat.get_firestore_client", return_value=MagicMock()), \
         patch("app.routers.chat.devotee_profile.get_profile", new_callable=AsyncMock, return_value={}), \
         patch("app.routers.chat.devotee_memory.get_memory_record", new_callable=AsyncMock,
               return_value=("", None, None)), \
         patch("app.services.chat_settings_service.resolve_verse_retry", resolve):
        client = TestClient(app)
        with client.websocket_connect("/ws/chat") as ws:
            ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
            ws.send_text(json.dumps({"query": "meri naukri chali gayi", "session_id": "s-1",
                                     "uid": "u-1", "god": "krishna"}))
            while json.loads(ws.receive_text())["type"] != "done":
                pass


def _scopes_asked(mock: AsyncMock) -> set:
    return {v for c in mock.await_args_list for v in (*c.args, *c.kwargs.values()) if v in ("live", "test")}


@pytest.mark.parametrize("live_value", [False, True])
def test_ws_chat_passes_the_live_switch(live_value):
    llm = _CapturingLLM()
    resolve = AsyncMock(return_value=live_value)
    _ws_turn(llm, resolve)
    assert llm.kwargs.get("verse_retry") is live_value
    assert _scopes_asked(resolve) == {"live"}


@pytest.mark.parametrize("test_value", [False, True])
def test_panel_preview_passes_the_test_switch(test_value):
    app = _make_app()
    mock_llm = _mock_llm(["Namaste"])
    resolve = AsyncMock(return_value=test_value)
    with patch("app.dependencies.get_retrieval_service", return_value=_mock_retrieval([])), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm), \
         patch("app.services.chat_settings_service.resolve_verse_retry", resolve):
        with TestClient(app) as client:
            r = client.post("/admin/api/profiles/test", json={
                "query": "I am stressed", "language": "en",
                "system_prompt_override": "SYS", "augmented_query_template_override": "{query}",
            })
    assert r.status_code == 200
    assert mock_llm.generate_stream.call_args.kwargs.get("verse_retry") is test_value
    assert _scopes_asked(resolve) == {"test"}


def test_panel_can_save_the_verse_retry_switch():
    app = _make_app()
    update = AsyncMock(return_value={"test": {}, "live": {}})
    with patch("app.services.chat_settings_service.update_settings", update), \
         patch("app.routers.admin_api_v2._resolve_identity", new_callable=AsyncMock,
               return_value={"kind": "api_key", "name": "test"}):
        with TestClient(app) as client:
            r = client.put("/admin/api/chat-settings", json={"scope": "test", "verse_retry": True})
    assert r.status_code == 200
    assert update.await_args.args[1] == "test"
    assert update.await_args.kwargs.get("verse_retry") is True
