"""[R-H75] The care check-in when someone comes back after a crisis (guide G16, architecture §A3).

Most people who told a god they wanted to die never came back; when they do, it is the one chance
to ask whether they found help. Owner 25 Nov, "two strengths":
- after the fixed crisis reply (level 3, crisis_at): remember gently, ask whether they could talk to
  someone, "I help you through people", the number;
- after a care note (level 2, care_at; about half are the judge's false alarms): only "how is your
  heart today?", nothing about the past, so a false alarm reads as plain warmth.
Within 14 days, once per event, on the god's opener only (never over a message they typed), and
never for people who only had ordinary sad talk. Behind the `care_return` switch.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.routers.chat import RETURN_OPEN_SIGNAL
from app.services import chat_flow, chat_settings_service, devotee_profile, safety
from tests.test_chat_ws import _build_rag_app
from tests.test_llm_router import FakeProvider, _service
from tests.test_risk_judge import _ASKS_ABOUT_SELF_HARM, _GODS, _History
from tests.test_shared_turn import _LLM, _SWITCHES, _Search

NOW = datetime(2026, 11, 25, 6, 0, tzinfo=timezone.utc)


def _ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


@pytest.fixture(autouse=True)
def _fresh_settings_cache():
    chat_settings_service._invalidate_cache()
    yield
    chat_settings_service._invalidate_cache()


@pytest.fixture
def ctx():
    tokens = []

    def _set(var, value):
        tokens.append((var, var.set(value)))

    yield _set
    for var, token in reversed(tokens):
        var.reset(token)


# ── who gets it ─────────────────────────────────────────────────────────────────
def test_a_crisis_in_the_last_14_days_gets_the_full_check_in():
    assert devotee_profile.care_return_kind({"crisis_at": _ago(3)}, NOW) == "crisis"
    assert devotee_profile.care_return_kind({"crisis_at": _ago(13.9)}, NOW) == "crisis"


def test_a_care_note_in_the_last_14_days_gets_the_soft_one():
    assert devotee_profile.care_return_kind({"care_at": _ago(2)}, NOW) == "care"


def test_the_crisis_wins_when_both_happened():
    assert devotee_profile.care_return_kind({"crisis_at": _ago(5), "care_at": _ago(1)}, NOW) == "crisis"


def test_nobody_else_gets_a_check_in():
    for profile in ({}, {"care_at": _ago(15)}, {"crisis_at": _ago(14.1)}, {"name": "Asha"}, None):
        assert devotee_profile.care_return_kind(profile, NOW) is None, profile


def test_once_per_event():
    done = {"crisis_at": _ago(5), "care_checkin_at": _ago(4)}
    assert devotee_profile.care_return_kind(done, NOW) is None
    # a new event after the last check-in gets its own
    assert devotee_profile.care_return_kind({**done, "care_at": _ago(1)}, NOW) == "care"
    assert devotee_profile.care_return_kind({**done, "crisis_at": _ago(1)}, NOW) == "crisis"


def test_stored_strings_and_naive_times_still_count():
    assert devotee_profile.care_return_kind({"crisis_at": _ago(2).isoformat()}, NOW) == "crisis"
    assert devotee_profile.care_return_kind({"care_at": _ago(2).replace(tzinfo=None)}, NOW) == "care"
    assert devotee_profile.care_return_kind({"care_at": "not a date"}, NOW) is None


# ── what the god is told ────────────────────────────────────────────────────────
def test_the_full_check_in_asks_about_help_in_the_gods_own_voice_and_never_asks_about_dying():
    for god in _GODS:
        note = safety.care_return_note(god, "crisis")
        assert "14416" in note, god
        assert "logon ke zariye" in note, god                       # God helps through people
        assert "never ask" in note.lower() and not _ASKS_ABOUT_SELF_HARM.search(note), god
        assert "sab theek ho jayega" in note.lower(), "the note names the promise it forbids"
    assert "madad karti hoon" in safety.care_return_note("ambe_maa", "crisis")
    assert "madad karti hoon" in safety.care_return_note("kali", "crisis")
    assert "madad karta hoon" in safety.care_return_note("krishna", "crisis")


def test_the_soft_check_in_says_nothing_about_the_past_or_a_helpline():
    for god in _GODS:
        note = safety.care_return_note(god, "care")
        assert "14416" not in note and "112" not in note, god
        assert "Tele-MANAS" not in note, god
        assert "mann kaisa hai" in note, god
        assert "do not mention" in note.lower(), god


# ── the step ────────────────────────────────────────────────────────────────────
def test_the_check_in_is_its_own_step_with_no_verse_no_practice_no_search(ctx):
    ctx(chat_flow.CARE_RETURN_KIND, "crisis")
    svc = _service([FakeProvider("gemini")], glm_languages=())
    plan = {"profile": "v26", "card": None}
    step = svc.v23_stage("namaste", [], plan)
    assert step == f"{chat_flow.CARE_RETURN}:crisis"
    assert svc.retrieval_skip_reason("namaste", [], plan) is not None


def test_it_comes_before_the_hold_but_after_care_and_harm(ctx):
    ctx(chat_flow.CARE_RETURN_KIND, "care")
    ctx(chat_flow.CRISIS_HOLD, True)
    assert chat_flow.care_stage([]) == f"{chat_flow.CARE_RETURN}:care"
    ctx(chat_flow.CARE_TURN, True)
    assert chat_flow.base_stage(chat_flow.care_stage([])) == chat_flow.CARE
    ctx(chat_flow.HARM_TURN, True)
    assert chat_flow.care_stage([]) == chat_flow.HARM_OTHER


def test_no_check_in_without_a_reason(ctx):
    ctx(chat_flow.CARE_RETURN_KIND, None)
    assert chat_flow.care_stage([]) is None


async def _collect(gen):
    return [d async for d in gen]


def _opener(god="krishna", stage_result=None):
    gem = FakeProvider("gemini", words=3)
    svc = _service([gem], glm_languages=())
    out = "".join(asyncio.run(_collect(svc.generate_stream(
        "namaste", [], [], "hi", system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
        flow_profile_id="v26", god=god, v20_plan={"profile": "v26", "card": None},
        stage_result=stage_result))))
    return gem, out


def test_the_opener_is_the_model_with_the_check_in_note_last_not_a_greeting_bank_line(ctx):
    ctx(chat_flow.CARE_RETURN_KIND, "crisis")
    result: dict = {}
    gem, _ = _opener(god="ambe_maa", stage_result=result)
    assert gem.last_messages, "the greeting bank answered instead of the model"
    sent = gem.last_messages[-1]["content"]
    assert sent.rstrip().endswith(safety.care_return_note("ambe_maa", "crisis").strip())
    assert result["stage"] == f"{chat_flow.CARE_RETURN}:crisis"


# ── the turn ────────────────────────────────────────────────────────────────────
class _Seen(_LLM):
    def __init__(self):
        super().__init__(reply="Aao. Kuch din pehle tumhara mann bahut bhaari tha.")
        self.kind_seen = "unset"

    async def generate_stream(self, query, context_chunks, history, language="en", **kwargs):
        self.kind_seen = chat_flow.CARE_RETURN_KIND.get()
        if kwargs.get("stage_result") is not None and self.kind_seen:
            kwargs["stage_result"]["stage"] = f"{chat_flow.CARE_RETURN}:{self.kind_seen}"
        async for t in super().generate_stream(query, context_chunks, history, language, **kwargs):
            yield t


def _ws(llm_svc, *, query, profile, switch_on=True, history=None):
    checkin, record = AsyncMock(), AsyncMock()
    switches = {**_SWITCHES, "care_return": switch_on}
    patches = [
        patch("app.services.chat_settings_service.resolve_settings", AsyncMock(return_value=switches)),
        patch("app.services.devotee_memory.get_memory_record", AsyncMock(return_value=("", None, None))),
        patch("app.services.devotee_profile.get_profile", AsyncMock(return_value=profile)),
        patch("app.services.devotee_profile.mark_crisis", AsyncMock()),
        patch("app.services.devotee_profile.mark_care", AsyncMock()),
        patch("app.services.devotee_profile.mark_care_checkin", checkin, create=True),
        patch("app.routers.chat._record_safety_event", record),
        patch("app.routers.chat.get_retrieval_service", return_value=_Search()),
        patch("app.routers.chat.get_firestore_client", return_value=MagicMock()),
    ]
    frames = []
    with _build_rag_app(llm_svc=llm_svc, history_svc=history or _History()) as (app, _):
        for p in patches:
            p.start()
        try:
            with TestClient(app).websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({"query": query, "session_id": "s-1", "uid": "u-1",
                                         "god": "shiva", "language": "hi"}))
                while True:
                    frames.append(json.loads(ws.receive_text()))
                    if frames[-1]["type"] in ("done", "error"):
                        break
        finally:
            for p in reversed(patches):
                p.stop()
    text = "".join(f.get("content", "") for f in frames if f["type"] == "token")
    return text, checkin, record


_RECENT_CRISIS = {"crisis_at": datetime.now(timezone.utc) - timedelta(days=3)}
_RECENT_CARE = {"care_at": datetime.now(timezone.utc) - timedelta(days=3)}


def test_back_after_a_crisis_the_god_speaks_first_with_any_god_and_it_is_remembered():
    svc = _Seen()
    text, checkin, _ = _ws(svc, query=RETURN_OPEN_SIGNAL, profile=dict(_RECENT_CRISIS))
    assert text, "a first chat with this god used to stay silent; a check-in speaks"
    assert svc.kind_seen == "crisis"
    checkin.assert_awaited_once()


def test_back_after_a_care_note_the_soft_one():
    svc = _Seen()
    text, checkin, _ = _ws(svc, query=RETURN_OPEN_SIGNAL, profile=dict(_RECENT_CARE))
    assert text and svc.kind_seen == "care"
    checkin.assert_awaited_once()


def test_switch_off_or_nothing_to_check_on_keeps_the_opener_silent():
    for profile, on in ((dict(_RECENT_CRISIS), False), ({}, True)):
        svc = _Seen()
        text, checkin, _ = _ws(svc, query=RETURN_OPEN_SIGNAL, profile=profile, switch_on=on)
        assert text == "" and svc.stream_calls == [], (profile, on)
        checkin.assert_not_awaited()


def test_never_over_a_message_they_typed():
    svc = _Seen()
    _, checkin, _ = _ws(svc, query="meri naukri chali gayi", profile=dict(_RECENT_CRISIS))
    assert svc.kind_seen is None
    checkin.assert_not_awaited()


def test_not_in_the_middle_of_a_visit():
    now = datetime.now(timezone.utc)
    hist = _History([{"role": "user", "content": "hi", "timestamp": now - timedelta(minutes=5)},
                     {"role": "assistant", "content": "Aao.", "timestamp": now - timedelta(minutes=5)}])
    svc = _Seen()
    text, checkin, _ = _ws(svc, query=RETURN_OPEN_SIGNAL, profile=dict(_RECENT_CRISIS), history=hist)
    assert text == "" and svc.stream_calls == []         # mid-visit the opener stays silent, as before
    checkin.assert_not_awaited()


def test_a_crisis_again_during_the_check_in_takes_the_crisis_path():
    hist = _History([{"role": "assistant", "content": "Aao. Kuch din pehle tumhara mann bahut bhaari tha.",
                      "stage": f"{chat_flow.CARE_RETURN}:crisis"}])
    svc = _Seen()
    text, checkin, record = _ws(svc, query="me jeena nhi chahti", profile=dict(_RECENT_CRISIS), history=hist)
    assert text.strip() == safety.crisis_reply("hi", god="shiva", chat_lang="hinglish").strip()
    assert svc.stream_calls == []
    record.assert_awaited_once()
    checkin.assert_not_awaited()


def test_care_return_is_a_per_scope_switch_that_starts_off():
    assert chat_settings_service._DEFAULTS["care_return"] is False
    db = MagicMock()
    with patch.object(chat_settings_service, "resolve_settings",
                      AsyncMock(return_value={**_SWITCHES, "care_return": True})):
        assert asyncio.run(chat_settings_service.resolve_care_return(db, "test")) is True


def test_no_wording_check_in_ever_asks_whether_they_want_to_die():
    for kind in ("crisis", "care"):
        for god in _GODS:
            assert not re.search(r"suicid|kill yourself|hurt(ing)? yourself\?", safety.care_return_note(god, kind),
                                 re.IGNORECASE), (god, kind)
