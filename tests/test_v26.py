"""V26 "V23 Voice" (Aryaman 2026-11-05): V23's flow with the server leading the voice. Code picks the
next thing to find out, marks "when" and "why", and says when assurance is allowed; the prompt owns how
it sounds. `v23` and every older profile must behave exactly as before.
"""
from __future__ import annotations

import pytest

from app.services import astro_text, chat_flow, llm
from tests.test_llm_router import FakeProvider, _service

_CARD = {"what": "they fought", "who": "", "when": "", "where": "", "summary": ""}
_VERSE = {"role": "assistant", "stage": chat_flow.C_VERSE,
          "content": "Maine Arjun se kaha tha,\n> कर्मण्येवाधिकारस्ते मा फलेषु कदाचन\n> karmanyevadhikaraste\n> Gita 2.47\n\"x\""}
_PROBLEM = "Jhagda hua tha 20 din pehle aur tab se baat band hai mere boyfriend se"


def _stage(replies, query, card=_CARD, asks=None, reader_offer=None):
    return chat_flow.decide_v26_stage(replies, query, card, seed_text="x", user_msgs=[_PROBLEM],
                                      ask_cap=chat_flow.V22_ASK_CAP, asks=asks, reader_offer=reader_offer)


def _v23(replies, query, card=_CARD):
    return chat_flow.decide_v20_stage(replies, query, card, seed_text="x", v22=True,
                                      ask_cap=chat_flow.V22_ASK_CAP, v23=True, user_msgs=[_PROBLEM])


def _reply(stage):
    return {"role": "assistant", "stage": stage, "content": "Kya hua?"}


# ── the flow's order is V23's ─────────────────────────────────────────────────
@pytest.mark.parametrize("replies", [
    [],
    [_reply("v_ask:who")],
    [_reply("v_ask:who"), _VERSE],
    [_reply("v_ask:who"), _VERSE, _reply("v_talk:when")],
    [_reply("v_ask:who"), _VERSE, _reply("v_talk:when"), _reply("v_talk:where")],
])
def test_the_step_is_always_v23s_step(replies):
    assert chat_flow.base_stage(_stage(replies, "theek hai ji")) == chat_flow.base_stage(_v23(replies, "theek hai ji"))


def test_v23_itself_gets_no_new_suffix():
    assert _v23([], _PROBLEM) == f"{chat_flow.V_ASK}:{chat_flow.V_ASK_FIRST}"
    assert llm._V23_PROFILES == frozenset({"v23"})


def test_the_profile_is_in_every_v23_flow_set():
    for group in (llm._V17_PROFILES, llm._V20_PROFILES, llm._V21_PROFILES, llm._V22_PROFILES,
                  llm._V23_FLOW_PROFILES, llm._RETURN_CHAT_PROFILES):
        assert "v26" in group


def test_the_verse_offer_and_practice_are_never_replaced_by_a_when():
    assert _stage([_reply("v_ask:who")], "kab hoga", asks="when") == chat_flow.C_VERSE
    offer = [_reply("v_ask:who"), _VERSE, _reply("v_talk:when"), _reply("v_talk:where"), _reply("c_talk_offer:0")]
    assert _stage(offer, "haan", reader_offer="yes", asks="other") == chat_flow.PRACTICE


# ── the code picks the next question ──────────────────────────────────────────
def test_next_slot_skips_what_is_known_and_what_was_asked():
    assert chat_flow.v26_next_slot(_CARD) == "who"
    assert chat_flow.v26_next_slot({**_CARD, "who": "boyfriend"}) == "when"
    assert chat_flow.v26_next_slot(_CARD, ["v_ask:who"]) == "when"
    assert chat_flow.v26_next_slot(_CARD, ["v_ask:when.who", "v_talk:when"]) == chat_flow.V26_MORE
    assert chat_flow.v26_next_slot(None) == "what"


def test_when_the_card_is_full_it_asks_the_next_thing_that_matters():
    full = {"what": "x", "who": "y", "when": "z"}
    assert chat_flow.v26_next_slot(full) == chat_flow.V26_MORE


def test_the_slot_rides_on_the_step():
    assert _stage([], _PROBLEM, asks="other") == f"{chat_flow.V_ASK}:who"


# ── when and why ──────────────────────────────────────────────────────────────
def test_a_when_is_marked_on_the_step():
    assert _stage([], "Wo kab wapas aayega", asks="when") == f"{chat_flow.V_ASK}:when.who"


def test_when_the_reader_fails_the_when_word_check_still_works():
    assert _stage([], "Wo kab wapas aayega", asks=None) == f"{chat_flow.V_ASK}:when.who"


def test_the_reader_wins_over_the_word_check():
    assert chat_flow.v26_parts(_stage([], "Kab se ye ho raha hai, pata nahi", asks="other"))[0] == ""


@pytest.mark.parametrize("asks", ["why_person", "why_me"])
def test_a_why_is_marked(asks):
    assert chat_flow.v26_parts(_stage([], "aisa kyu ho raha hai", asks=asks))[0] == asks


def test_the_second_when_after_the_verse_goes_to_the_offer():
    replies = [_reply("v_ask:who"), _VERSE, _reply("v_talk:when.when")]
    assert chat_flow.base_stage(_stage(replies, "batao kab", asks="when")) == chat_flow.C_TALK_OFFER


def test_the_first_when_after_the_verse_is_answered():
    replies = [_reply("v_ask:who"), _VERSE]
    assert chat_flow.v26_parts(_stage(replies, "batao kab", asks="when"))[0] == "when"


def test_after_the_offer_a_when_stays_on_the_talk_step():
    replies = [_reply("v_ask:who"), _VERSE, _reply("v_talk:when.when"), _reply("c_talk_offer:0")]
    stage = _stage(replies, "batao kab", asks="when", reader_offer="other")
    assert chat_flow.base_stage(stage) == chat_flow.V_WAIT and chat_flow.v26_parts(stage)[0] == "when"


# ── a word in the message is not a request ────────────────────────────────────
_AFTER_VERSE = [_reply("v_ask:who"), _VERSE]


def test_saying_they_do_puja_is_not_asking_for_a_practice():
    q = "Main roz puja karta hun fir bhi aisa kyu ho raha hai"
    assert chat_flow.base_stage(_v23(_AFTER_VERSE, q)) == chat_flow.PRACTICE     # what V23's word list does
    stage = _stage(_AFTER_VERSE, q, asks="why_me")
    assert chat_flow.base_stage(stage) == chat_flow.V_TALK and chat_flow.v26_parts(stage)[0] == "why_me"


def test_a_real_ask_for_a_practice_still_gets_it():
    assert _stage(_AFTER_VERSE, "koi upay batao", asks="practice") == chat_flow.PRACTICE
    assert _stage(_AFTER_VERSE, "ab main kya karun iske liye", asks="practice") == chat_flow.PRACTICE


def test_when_the_reader_fails_the_word_list_still_decides():
    assert _stage(_AFTER_VERSE, "koi upay batao", asks=None) == chat_flow.PRACTICE


def test_a_yes_to_the_offer_is_not_touched_by_the_reader():
    hist = [*_AFTER_VERSE, _reply("v_talk:when"), _reply("v_talk:more"), _reply("c_talk_offer:0")]
    assert _stage(hist, "haan puja batao", asks="other", reader_offer="yes") == chat_flow.PRACTICE


# ── limits on every step, the practice in the named language ──────────────────
def test_every_talking_step_carries_the_limits():
    for stage in ("v_ask:who", "v_talk:when", "v_wait", "v_stay", "c_verse:0"):
        note = llm._v26_note(stage, _CARD, False)
        assert "never give their reason" in note and "Promise no outcome" in note, stage


def test_the_practice_names_the_chat_language():
    assert "Hinglish (Hindi in Roman letters)" in llm._v26_note("practice", _CARD, False, lang="hi-en")
    assert "Hindi in Devanagari" in llm._v26_note("practice", _CARD, False, lang="hi")
    assert "Promise no outcome" in llm._v26_note("practice", _CARD, False, lang="en")


def test_the_return_opening_carries_the_limits():
    assert "never give their reason" in llm._v26_return_note(chat_flow.R_OPEN, {"summary": "x"})


# ── coming back ───────────────────────────────────────────────────────────────
def test_the_return_opening_hands_over_the_problem_and_the_practice():
    ret = {"summary": "Lost job, hiding it from family", "point": "interview on Monday", "practice": "Chant 108 times"}
    note = llm._v26_return_note(chat_flow.R_OPEN, ret)
    for fact in ("Lost job, hiding it from family", "interview on Monday", "Chant 108 times", "ASSURANCE: no"):
        assert fact in note
    assert "Ask how" not in note     # the prompt owns how it is said


def test_the_return_opening_says_none_when_no_practice_was_given():
    note = llm._v26_return_note(chat_flow.R_OPEN, {"summary": "x", "point": "", "practice": ""})
    assert "THE PRACTICE YOU GAVE: none" in note and "FOLLOW UP: x" in note


def test_other_return_steps_keep_their_notes():
    assert llm._v26_return_note(chat_flow.R_INVITE, {"summary": "x"}) is None


# ── notes say the step, the prompt owns the voice ─────────────────────────────
def test_the_note_names_the_step_only():
    note = llm._v26_note(f"{chat_flow.V_TALK}:when.who", _CARD, assure=False)
    assert "THEY ASKED: WHEN" in note and "who is involved" in note and "ASSURANCE: no" in note
    assert "they fought" in note
    for told in ("not alone", "akele", "in your own voice", "will not leave", "Tell them"):
        assert told not in note


def test_the_verse_note_keeps_the_format_and_drops_the_promise():
    note = llm._v26_note(chat_flow.C_VERSE, _CARD, assure=True)
    assert "ORIGINAL Sanskrit shloka in DEVANAGARI" in note and "A verse is REQUIRED" in note
    assert "they will get there" not in note.lower() and "what they want to happen" not in note.lower()
    assert "who is involved" in note


def test_the_practice_note_stops_for_the_come_back_line():
    note = llm._v26_note(chat_flow.PRACTICE, _CARD, assure=False)
    assert note.startswith(llm._V24_PRACTICE_NOTE) and "Then STOP" in note
    assert "language of this chat" in note


def test_the_offer_and_goodbye_keep_their_notes():
    assert llm._v26_note("c_talk_offer:0", _CARD, assure=False) is None
    assert llm._v26_note(chat_flow.C_CLOSE, _CARD, assure=False) is None


def test_assurance_only_on_the_first_reply_and_first_after_the_verse():
    assert llm._v26_assure("v_ask:who", []) is True
    assert llm._v26_assure("v_ask:when", [_reply("v_ask:who")]) is False
    assert llm._v26_assure("v_talk:who", [_reply("v_ask:who"), _VERSE]) is True
    assert llm._v26_assure("v_talk:when", [_reply("v_ask:who"), _VERSE, _reply("v_talk:who")]) is False
    assert llm._v26_assure("v_stay:more", [_VERSE]) is False


def test_the_card_prompt_adds_where_and_v23s_card_is_untouched():
    assert '"where"' in llm.V26_CARD_PROMPT and '"where"' not in llm.PROBLEM_CARD_PROMPT
    assert llm._parse_card('{"what":"a","who":"","when":"","where":"Pune","summary":""}')["where"] == "Pune"
    assert "where" not in llm._parse_card('{"what":"a","who":"","when":"","summary":""}')


@pytest.mark.parametrize("raw,want", [
    ('{"answer":"when"}', "when"), ('{"answer":"why_me"}', "why_me"), ('{"answer":"other"}', "other"),
    ('{"answer":"yes"}', None), ("no json", None),
])
def test_the_reader_answer_is_parsed(raw, want):
    assert llm._parse_reader(raw, "asks") == want


# ── end to end ────────────────────────────────────────────────────────────────
_SYS = ("TOP\nTHEY ASKED WHEN\nwhen rules\nTHEY ASKED WHY\nwhy rules\nEND OF ASKED SECTIONS\nBOTTOM")


async def _turn(query, history, plan):
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    out = [d async for d in svc.generate_stream(
        query, [], history, "hi", system_prompt_override=_SYS,
        augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
        flow_profile_id="v26", god="krishna", v20_plan=plan)]
    return gemini, "".join(out)


@pytest.mark.asyncio
async def test_the_when_section_reaches_gemini_only_on_a_when():
    g, _ = await _turn("wo kab aayega", [], {"profile": "v26", "card": _CARD, "asks": "when"})
    assert "when rules" in g.last_system and "why rules" not in g.last_system
    g, _ = await _turn("roz puja karta hun fir bhi mere saath aisa kyu ho raha hai", [],
                       {"profile": "v26", "card": _CARD, "asks": "why_me"})
    assert "why rules" in g.last_system and "when rules" not in g.last_system
    g, _ = await _turn(_PROBLEM, [], {"profile": "v26", "card": _CARD, "asks": "other"})
    assert "why rules" not in g.last_system and "when rules" not in g.last_system
    assert "BOTTOM" in g.last_system


@pytest.mark.asyncio
async def test_the_practice_ends_with_the_come_back_line_and_no_chart():
    hist = [{"role": "user", "content": _PROBLEM}, _reply("v_ask:who"),
            {"role": "user", "content": "x"}, _VERSE,
            {"role": "user", "content": "y"}, _reply("v_talk:when"),
            {"role": "user", "content": "z"}, _reply("v_talk:where"),
            {"role": "user", "content": "w"}, _reply("c_talk_offer:0")]
    _, text = await _turn("haan", hist, {"profile": "v26", "card": _CARD, "asks": "other", "reader_offer": "yes"})
    assert text.rstrip().endswith(astro_text.come_back_line("hi-en", False).strip()) \
        or text.rstrip().endswith(astro_text.come_back_line("en", False).strip()) \
        or text.rstrip().endswith(astro_text.come_back_line("hi", False).strip())


@pytest.mark.asyncio
async def test_a_plan_runs_the_helpers_and_keeps_the_card_going_after_the_verse():
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    calls = []

    async def card(msgs, prompt=llm.PROBLEM_CARD_PROMPT):
        calls.append(("card", prompt))
        return _CARD

    async def read(kind, god_q, reply):
        calls.append((kind, god_q))
        return "when" if kind == "asks" else "yes"

    svc.extract_problem_card = card
    svc.read_reply = read
    hist = [{"role": "user", "content": _PROBLEM}, _VERSE]
    plan = await svc.plan_v20_turn("kab hoga", hist, None, "krishna", flow_profile_id="v26")
    assert plan["card"] == _CARD and plan["asks"] == "when" and plan["reader_offer"] is None
    assert ("card", llm.V26_CARD_PROMPT) in calls

    hist.append(_reply("c_talk_offer:0"))
    plan = await svc.plan_v20_turn("ye", hist, None, "krishna", flow_profile_id="v26")
    assert plan["reader_offer"] == "yes"


@pytest.mark.asyncio
async def test_a_safety_message_runs_no_helpers():
    svc = _service([FakeProvider("gemini")], glm_languages=())

    async def boom(*a, **k):
        raise AssertionError("helper ran")

    svc.extract_problem_card = boom
    svc.read_reply = boom
    text = next(iter(chat_flow._SAFETY_PHRASES))
    plan = await svc.plan_v20_turn(text, [], None, "krishna", flow_profile_id="v26")
    assert plan["card"] is None and "asks" not in plan
