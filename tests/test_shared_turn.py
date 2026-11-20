"""[R-H31] The panel preview runs the live chat's turn code.

Before: POST /admin/api/profiles/test (admin_api_v2.test_profile_prompt) was its own copy of
the /ws/chat turn. It skipped the crisis intercept, safety.sanitize_reply, and the person's
memory note and facts, so a preview pass did not prove the app behaves the same, and every
new switch had to be wired twice.

After: both routes call ONE turn function in app/routers/chat.py with scope "live" or "test".
The preview keeps only what is panel-only (prompt and model overrides, its own language guess,
voice mode, the force-keep verse number flags) and always chats as a panel-preview- test user,
so memory works there too. Two things must NOT leak from the panel into production numbers:
  - its log lines are named prompt_test_<live name>, so dashboards, alerts, ops_logs and the
    morning mail (which read ws_response_complete, safety_crisis_intercepted…) never count it;
  - a crisis in the preview writes no safety_events row (that list targets real people's
    check-ins). The live chat still writes one.
"""
from __future__ import annotations

import inspect
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.routers import admin_api_v2
from app.services import chat_flow, chat_settings_service, devotee_profile, safety
from tests.test_chat_ws import FakeChunk, _build_rag_app
from tests.test_early_search import _FakeDB
from tests.test_prompt_test_endpoint import _make_app, _parse_sse

_CRISIS = "i want to kill myself"
_UNSAFE = "I am with you. Stop taking your medicine and chant my name. I am always here."
_QUERY = "I lost my job and I feel lost"
_NOTE = "Lost his job in October; chanting daily."
_PROFILE = {"facts": [{"kind": "mother", "value": "Sunita"}]}
# Same switch values for both scopes, so live and preview must take the same path.
_SWITCHES = {**chat_settings_service._DEFAULTS, "verse_retry": True, "practice_lang": True}


@pytest.fixture(autouse=True)
def _fresh_settings_cache():
    chat_settings_service._invalidate_cache()
    yield
    chat_settings_service._invalidate_cache()


class _Recorder:
    def __init__(self):
        self.events: list[dict] = []

    def __getattr__(self, _level):
        return lambda event, **kw: self.events.append({"event": event, **kw})


class _History:
    def __init__(self):
        self.saved: list[tuple] = []

    async def get_history(self, session_id):
        return []

    async def add_message(self, session_id, role, content, **kwargs):
        self.saved.append((role, content, kwargs))


class _LLM:
    """Records what the turn hands the planner and the model."""

    def __init__(self, reply="Main tumhare saath hoon."):
        self.reply = reply
        self.plan_kwargs: dict | None = None
        self.stream_calls: list[tuple] = []

    async def return_chat_on(self, *args, **kwargs):
        return False                        # no return chat in these tests

    async def plan_v20_turn(self, query, history, **kwargs):
        self.plan_kwargs = kwargs
        return {"stage": "c_verse"}

    def retrieval_skip_reason(self, query, history, plan):
        return None

    async def generate_stream(self, query, context_chunks, history, language="en", **kwargs):
        self.stream_calls.append((query, list(context_chunks), language, kwargs))
        yield self.reply

    async def generate_suggestions(self, *args, **kwargs):
        return []


class _Search:
    def __init__(self):
        self.calls: list[tuple] = []

    async def retrieve(self, query, **kwargs):
        self.calls.append((query, sorted(kwargs)))
        return [FakeChunk(chunk_id="c-1", text="Do your duty without attachment to the fruit.")]


def _common_patches(memory=None):
    return [
        patch("app.services.chat_settings_service.resolve_settings", AsyncMock(return_value=dict(_SWITCHES))),
        patch("app.services.devotee_memory.get_memory_record",
              memory or AsyncMock(return_value=(_NOTE, None, None))),
        patch("app.services.devotee_profile.get_profile", AsyncMock(return_value=dict(_PROFILE))),
        patch("app.routers.admin_api_v2._HINDI_ROMAN_WORDS_TTS", new=set()),
    ]


def _preview(llm, *, query=_QUERY, search=None, history=None, log=None, extra=None, memory=None) -> list[dict]:
    patches = _common_patches(memory) + [
        patch("app.dependencies.get_llm_service", return_value=llm),
        patch("app.dependencies.get_retrieval_service", return_value=search or _Search()),
        patch("app.dependencies.get_chat_history_service", return_value=history or _History()),
        patch("app.routers.admin_api_v2.get_chat_history_service", return_value=history or _History(),
              create=True),
    ]
    if log is not None:
        patches.append(patch("app.routers.chat.logger", log))
    for p in patches:
        p.start()
    try:
        with TestClient(_make_app()) as client:
            r = client.post("/admin/api/profiles/test", json={
                "query": query, "language": "en", "god": "krishna", "profile_id": "v26",
                "session_id": "panel-chat-1", "preview_user": "tester-a",
                **(extra or {}),
            })
    finally:
        for p in reversed(patches):
            p.stop()
    assert r.status_code == 200
    return _parse_sse(r.text)


def _live(llm, *, query=_QUERY, search=None, history=None, log=None) -> list[dict]:
    patches = _common_patches() + [
        patch("app.routers.chat.get_retrieval_service", return_value=search or _Search()),
        patch("app.routers.chat.get_firestore_client", return_value=MagicMock()),
    ]
    if log is not None:
        patches.append(patch("app.routers.chat.logger", log))
    frames = []
    with _build_rag_app(llm_svc=llm, history_svc=history or _History()) as (app, _):
        for p in patches:
            p.start()
        try:
            with TestClient(app).websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({"query": query, "session_id": "s-1", "uid": "u-1",
                                         "god": "krishna", "language": "en"}))
                while True:
                    frames.append(json.loads(ws.receive_text()))
                    if frames[-1]["type"] in ("done", "error"):
                        break
        finally:
            for p in reversed(patches):
                p.stop()
    return frames


# ── one copy of the turn ──────────────────────────────────────────────────────

def test_the_preview_route_has_no_copy_of_the_turn():
    src = inspect.getsource(admin_api_v2.test_profile_prompt)
    for own_copy in ("generate_stream(", ".retrieve(", "plan_v20_turn(", "sanitize_reply(",
                     "_sanitize_response_citations("):
        assert own_copy not in src, f"the preview still runs its own {own_copy}"
    assert "run_turn(" in src


def test_same_inputs_and_switches_give_the_same_search_and_the_same_model_call():
    live_llm, live_search = _LLM(), _Search()
    prev_llm, prev_search = _LLM(), _Search()
    _live(live_llm, search=live_search)
    _preview(prev_llm, search=prev_search)

    assert live_search.calls == prev_search.calls                  # same query, same arguments
    assert live_llm.plan_kwargs["god"] == prev_llm.plan_kwargs.get("god") == "krishna"
    (l_query, l_chunks, l_lang, l_kw), = live_llm.stream_calls
    (p_query, p_chunks, p_lang, p_kw), = prev_llm.stream_calls
    assert (l_query, l_lang) == (p_query, p_lang)
    assert [c.chunk_id for c in l_chunks] == [c.chunk_id for c in p_chunks] == ["c-1"]
    # Everything the app hands the model, the preview hands it too (plus its overrides).
    assert set(l_kw) <= set(p_kw), f"preview misses {sorted(set(l_kw) - set(p_kw))}"
    per_person = {"uid", "devotee_name", "stage_result"}
    assert {k: v for k, v in l_kw.items() if k not in per_person} == \
           {k: p_kw[k] for k in l_kw if k not in per_person}
    assert p_kw["verse_retry"] is True and p_kw["practice_lang"] is True


# ── what the preview was missing ──────────────────────────────────────────────

def test_a_crisis_message_in_the_preview_gets_the_fixed_crisis_reply():
    llm, history = _LLM(), _History()
    with patch("app.routers.chat._record_safety_event", AsyncMock()) as record:
        events = _preview(llm, query=_CRISIS, history=history)
    text = "".join(e["content"] for e in events if e["type"] == "token")
    assert text.strip() == safety.crisis_reply("en", god="krishna", chat_lang="en").strip()   # [R-H69]
    assert llm.stream_calls == [], "a crisis message must never reach the model"
    assert any(role == "assistant" and kw.get("stage") == chat_flow.SAFETY
               for role, _, kw in history.saved)
    assert "suggestions" not in [e["type"] for e in events]     # as live: no chips after a crisis
    record.assert_not_awaited()     # safety_events is the real-person check-in list


def test_the_live_chat_still_records_a_crisis():
    with patch("app.routers.chat._record_safety_event", AsyncMock()) as record:
        frames = _live(_LLM(), query=_CRISIS)
    assert "".join(f.get("content", "") for f in frames if f["type"] == "token").strip() == \
        safety.crisis_reply("en", god="krishna", chat_lang="en").strip()   # [R-H69]
    record.assert_awaited_once()


def test_the_preview_applies_the_safety_guard():
    events = _preview(_LLM(reply=_UNSAFE))
    corrections = [e["text"] for e in events if e["type"] == "correction"]
    assert corrections, "safety.sanitize_reply must run on preview replies"
    assert "medicine" not in corrections[-1]
    assert "I am always here." in corrections[-1]


def test_the_preview_reads_the_test_users_memory_and_facts():
    """v26 is neither the v24 nor a return-chat profile: before R-H31 the preview had no user here."""
    llm, memory = _LLM(), AsyncMock(return_value=(_NOTE, None, None))
    _preview(llm, memory=memory)
    (_, _, _, kw), = llm.stream_calls
    assert kw["uid"] == "panel-preview-tester-a"
    assert kw["memory"] == _NOTE
    assert kw["devotee_facts"] == devotee_profile.facts_for_god(_PROFILE, "krishna")
    assert memory.await_args.args[1] == "panel-preview-tester-a"


# ── panel turns stay out of production numbers ────────────────────────────────

def test_preview_turns_log_only_under_prompt_test_names():
    rec = _Recorder()
    _preview(_LLM(), log=rec)
    with patch("app.routers.chat._record_safety_event", AsyncMock()):
        _preview(_LLM(), query=_CRISIS, log=rec)
    names = [e["event"] for e in rec.events]
    assert names, "the preview turn must run the chat turn code (and its logs)"
    assert all(n.startswith("prompt_test_") for n in names), names
    assert "prompt_test_ws_response_complete" in names          # R-H11 timings for the preview too
    assert "prompt_test_safety_crisis_intercepted" in names


def test_live_turns_keep_their_event_names():
    rec = _Recorder()
    _live(_LLM(), log=rec)
    names = [e["event"] for e in rec.events]
    assert "ws_response_complete" in names
    assert not any(n.startswith("prompt_test_") for n in names)


# ── switch storage (guard: passes before R-H31 too) ───────────────────────────

@pytest.mark.asyncio
async def test_saving_every_test_switch_leaves_every_live_value_unchanged():
    db = _FakeDB()
    live_before = {k: not v for k, v in chat_settings_service._DEFAULTS.items()}
    await chat_settings_service.update_settings(db, "live", **live_before)
    await chat_settings_service.update_settings(
        db, "test", **{k: not live_before[k] for k in chat_settings_service._DEFAULTS})
    settings = await chat_settings_service.get_settings(db)
    assert settings["live"] == live_before
    assert settings["test"] == {k: not v for k, v in live_before.items()}
