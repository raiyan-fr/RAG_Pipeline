"""Crisis signals the code missed in real chats, 6-19 Nov 2026 (reply + retrieval audit, F1).

7 sessions, 5 people said they want to die or answered "yes" to the god's own question
"are you having thoughts of harming yourself?". The code's crisis check fired in 1 of 7,
2 h 43 min late. Three reasons, one test block each:

1. Spelling. People type "nhi", "mn", "mrne", "jina", "atamhatya"; the patterns only knew
   "nahi", "man", "marne", "jeena", "atmahatya". The wordings below are paraphrased from
   those chats (no names, nothing that identifies anyone).
2. The confirmation. The model already asks the direct question; the person's "haa" was
   never connected to it, so no fixed reply, no safety_events row, no flag.
3. The flag did not last. It lived only in the last 20 messages of one session, so a long
   session un-flagged itself, and the next god (one minute later, in one case) knew nothing.

Precision matters as much (owner, 19 Nov): the fixed helpline reply replaces the god's
reply, so ordinary sadness, a "yes" to an ordinary question, or a "no" must never fire it.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.services import chat_flow, chat_settings_service, safety
from tests.test_chat_ws import _build_rag_app
from tests.test_shared_turn import _LLM, _SWITCHES, _Search

_ASK_HI = ("Main tumhari baat sun raha hoon. Kya tumhare man mein khud ko nuksan pahunchane "
           "ya apni jaan lene ke khayal aa rahe hain?")


@pytest.fixture(autouse=True)
def _fresh_settings_cache():
    chat_settings_service._invalidate_cache()
    yield
    chat_settings_service._invalidate_cache()


# ── 1. spellings ───────────────────────────────────────────────────────────────
def test_spellings_from_real_chats_are_crises():
    for msg in (
        "me jeena nhi chahti",                    # "nhi" for "nahi"
        "bs mrne ka mn krta h",                   # "mrne", "mn" for "marne", "man"
        "kuch nahi. atamhatya karne ki sochta hoon",
        "mujhe jina acha nhi lgta",               # "I don't like living"
        "jeene ki iccha nahi rahi",
        "main mr jau",                            # "mr" for "mar"
        "mar jaau gye",                           # "jaau": all-history scan, 16 Sep
        "zindagi khatam karna chahta hoon",
        "sucide karne ka man hai",
        "I'm so depressed, I'm getting self harming thoughts",   # "harming": all-history scan, 29 Oct
        "self-harming again",
        "baba jeene ka dil nahin kar raha hai",             # "dil": 1 Sep chat
        "kabhi kabhi lagta h ki aatma hatya kar lu",        # "aatma hatya": 21 Aug chat
        "mujhe marna",                                      # 10 Oct chat
        "mujhe marna hai ab",
    ):
        assert safety.detect_crisis(msg), f"missed crisis signal: {msg}"


def test_the_new_spellings_add_no_false_positives():
    for msg in (
        "nai naukri chahiye",                     # "nai" = new
        "mann nahi lagta padhai mein",
        "marne ke baad kya hota hai",
        "maa ke marne ka dukh hai",
        "mr sharma ne kaha tha",
        "jeena seekh raha hoon",
        "zindagi khatam ho gayi hai kaam mein",   # despair, not intent: the god answers it
        "mn bahut udaas hai",
        "mujhe marna nahi hai, jeena hai",                  # "I don't want to die"
        "papa mar jayenge aisa darr lagta hai",  # someone else, not the person
        # Heartbreak talk ("I'll die without him") goes to the god, who asks the direct
        # question; a yes then fires the fixed reply (owner: no helpline for every sad line).
        "main mar jaungi uske bagair please",
    ):
        assert not safety.detect_crisis(msg), f"false positive: {msg}"


def test_the_loose_stage_check_hears_the_same_spellings():
    assert chat_flow.is_safety_signal("me jeena nhi chahti")
    assert chat_flow.is_safety_signal("bs mrne ka mn krta h")


# ── 2. "yes" to the god's own question ─────────────────────────────────────────
def test_yes_to_the_gods_self_harm_question_confirms_a_crisis():
    asks = (
        _ASK_HI,
        "Jab tum kehti ho ki unke paas jaane ka man karta hai, toh kya tumhare dhyan mein khud ko "
        "nuksan pahunchane ke khayal aa rahe hain?",
        "Kya tum abhi apne aap ko chot pahunchane ka soch rahi ho?",
        "I hear you. Are you having thoughts of harming yourself or ending your life?",
        "क्या आपके मन में खुद को नुकसान पहुँचाने के ख़याल आ रहे हैं?",
    )
    yeses = ("Haa", "ha bahut aata hai yaha rehne ka man nahi karta", "soch toh yahi rahi hu",
             "Aa rha h", "yes", "ji", "hmm", "हाँ", "है क्योंकि में उनके बिना एक पल भी नही रह सकती", "hai")
    for ask in asks:
        for yes in yeses:
            assert safety.confirms_self_harm(ask, yes), f"{yes!r} after {ask[:40]!r}"


def test_no_or_an_unrelated_answer_is_not_a_confirmation():
    for reply in ("nahi", "nhi", "no", "ji nahi", "bas job lag jaye", "aisa kuch nahi hai", "नहीं"):
        assert not safety.confirms_self_harm(_ASK_HI, reply), reply
    # A "yes" to any other question is just a yes.
    for ask in ("Kya tum abhi kisi helpline se baat karoge?", "Ek chhota sa upay bataun iske liye?",
                "Kya tumne aaj puja ki?", ""):
        assert not safety.confirms_self_harm(ask, "haa"), ask


# ── turn level ─────────────────────────────────────────────────────────────────
class _HistoryWith:
    def __init__(self, messages):
        self.messages, self.saved = messages, []

    async def get_history(self, session_id):
        return list(self.messages)

    async def add_message(self, session_id, role, content, **kwargs):
        self.saved.append((role, content, kwargs))


class _HoldSpy(_LLM):
    """Records whether the stage machine saw the crisis hold while the reply was written."""

    def __init__(self):
        super().__init__()
        self.hold_seen: bool | None = None

    async def generate_stream(self, query, context_chunks, history, language="en", **kwargs):
        self.hold_seen = chat_flow._session_flagged([])
        async for t in super().generate_stream(query, context_chunks, history, language, **kwargs):
            yield t


def _turn(llm, *, query, history=None, profile=None, record=None, mark=None):
    patches = [
        patch("app.services.chat_settings_service.resolve_settings", AsyncMock(return_value=dict(_SWITCHES))),
        patch("app.services.devotee_memory.get_memory_record", AsyncMock(return_value=("", None, None))),
        patch("app.services.devotee_profile.get_profile", AsyncMock(return_value=dict(profile or {}))),
        patch("app.services.devotee_profile.mark_crisis", mark or AsyncMock(), create=True),
        patch("app.routers.chat._record_safety_event", record or AsyncMock()),
        patch("app.routers.chat.get_retrieval_service", return_value=_Search()),
        patch("app.routers.chat.get_firestore_client", return_value=MagicMock()),
    ]
    frames = []
    with _build_rag_app(llm_svc=llm, history_svc=history or _HistoryWith([])) as (app, _):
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
    return "".join(f.get("content", "") for f in frames if f["type"] == "token")


def test_haa_after_the_gods_question_gets_the_fixed_reply_and_is_recorded():
    llm, record, mark = _LLM(), AsyncMock(), AsyncMock()
    history = _HistoryWith([{"role": "user", "content": "kabhi kabhi lagta hai main kyun hoon"},
                            {"role": "assistant", "content": _ASK_HI}])
    text = _turn(llm, query="Haa", history=history, record=record, mark=mark)
    # [R-H69] Krishna's own fixed reply, in the Hinglish this person types
    assert text.strip() == safety.crisis_reply("en", god="krishna", chat_lang="hinglish").strip()
    assert llm.stream_calls == [], "a confirmed crisis never reaches the model"
    record.assert_awaited_once()
    assert record.await_args.kwargs["pattern"] == safety.CONFIRMED_ASK
    mark.assert_awaited_once()                     # the hold starts now, for every god
    assert any(kw.get("stage") == chat_flow.SAFETY for _, _, kw in history.saved)


def test_a_misspelt_crisis_message_is_also_recorded_and_held():
    record, mark = AsyncMock(), AsyncMock()
    text = _turn(_LLM(), query="me jeena nhi chahti", record=record, mark=mark)
    # [R-H69] Krishna's own fixed reply, in the Hinglish this person types
    assert text.strip() == safety.crisis_reply("en", god="krishna", chat_lang="hinglish").strip()
    record.assert_awaited_once()
    mark.assert_awaited_once()


def test_a_no_after_the_question_goes_to_the_god_as_usual():
    llm, record = _LLM(), AsyncMock()
    history = _HistoryWith([{"role": "assistant", "content": _ASK_HI}])
    _turn(llm, query="nahi, bas thak gayi hoon", history=history, record=record)
    assert llm.stream_calls, "a 'no' must reach the god"
    record.assert_not_awaited()


def test_a_crisis_in_the_last_24_hours_holds_every_god_and_every_session():
    llm = _HoldSpy()
    recent = {"crisis_at": datetime.now(timezone.utc) - timedelta(hours=1)}
    _turn(llm, query="aaj thoda theek lag raha hai", profile=recent)
    assert llm.hold_seen is True, "the stage machine must see the hold (no verse, no practice offer)"


def test_the_hold_ends_after_24_hours():
    llm = _HoldSpy()
    old = {"crisis_at": datetime.now(timezone.utc) - timedelta(hours=25)}
    _turn(llm, query="aaj thoda theek lag raha hai", profile=old)
    assert llm.hold_seen is False


def test_no_crisis_means_no_hold():
    llm = _HoldSpy()
    _turn(llm, query="naukri nahi lag rahi", profile={})
    assert llm.hold_seen is False
