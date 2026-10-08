"""V19 flow (Aryaman's drawing, 2026-10-08): chat_flow.decide_v19_stage.

Each test is one moment in a conversation: the god's earlier replies (with the
stage code recorded on them), the devotee's new message, and the problem card.
"""
from app.services import chat_flow as cf
from app.services.llm import _companion_fixed_line, _parse_card, _v19_directive

SEED = "mann pareshan hai"
VERSE = "I told Arjun —\n> कर्मण्येवाधिकारस्ते\n> — Bhagavad Gita 2.47\n\"Your right is to the work.\"\n\nThis means…"


def r(stage, content="..."):
    return {"stage": stage, "content": content}


def card(what="", who="", want="", relation="none"):
    return {"what": what, "who": who, "want": want,
            "summary": f"You {what}" if what else "", "relation": relation}


def decide(replies, query, c=None, returning=False):
    return cf.decide_v19_stage(replies, query, c, SEED, returning=returning)


GREET = r(None, "How are you feeling today?")


# ── understand: the card gates the verse ─────────────────────────────────────
def test_feeling_only_asks_what_happened():
    assert decide([GREET], "not good, very sad", card()) == "v_ask:what"


def test_asks_first_empty_box_in_order():
    assert decide([GREET], "my wife and I fight", card("fight every day")) == "v_ask:who"
    assert decide([GREET, r("v_ask:who")], "with my wife", card("fight", "wife")) == "v_ask:want"


def test_full_card_goes_to_check_not_verse():
    c = card("fight every day", "wife", "peace at home")
    assert decide([GREET, r("v_ask:want")], "i want peace", c) == cf.C_CONFIRM


def test_who_and_want_are_asked_only_once():
    c = card("lost job", "", "")
    replies = [GREET, r("v_ask:who"), r("v_ask:want")]
    assert decide(replies, "dont want to say", c) == cf.C_CONFIRM


def test_question_cap_forces_the_check():
    replies = [GREET] + [r("v_ask:what")] * 4
    assert decide(replies, "hmm just bad", card()) == cf.C_CONFIRM


def test_unsure_gets_choices_once():
    assert decide([GREET], "pata nahi", card()) == cf.C_FIND_CHOICES
    assert decide([GREET, r(cf.C_FIND_CHOICES)], "pata nahi", card()) == "v_ask:what"


def test_remedy_before_problem():
    assert decide([GREET], "just tell me a mantra", card()) == cf.C_FIND_ASK_FIRST


def test_helper_failure_falls_back_and_never_stalls():
    assert decide([GREET], "sad", None) == "v_ask:what"
    assert decide([GREET], "my boss shouts at me in front of everyone", None) == cf.C_CONFIRM


# ── the check ────────────────────────────────────────────────────────────────
def test_yes_at_check_gives_verse():
    assert decide([GREET, r(cf.C_CONFIRM)], "haan", card("x", "y", "z")) == cf.C_VERSE


def test_bare_no_asks_what_was_missed():
    assert decide([GREET, r(cf.C_CONFIRM)], "no", card("x")) == "v_ask:missed"


def test_no_with_correction_checks_again_then_verse_anyway():
    c = card("x")
    assert decide([GREET, r(cf.C_CONFIRM)], "no it is about my father not my wife", c) == cf.C_CONFIRM
    assert decide([GREET, r(cf.C_CONFIRM), r(cf.C_CONFIRM)], "no", c) == cf.C_VERSE


def test_no_one_talks_to_me_is_not_a_no():
    assert decide([GREET, r(cf.C_CONFIRM)], "no one talks to me at home", card("x")) == cf.C_VERSE


# ── after the verse: make it theirs, then offer ──────────────────────────────
def test_two_make_it_theirs_moves_then_offer():
    seq = [GREET, r(cf.C_CONFIRM), r(cf.C_VERSE, VERSE)]
    first = decide(seq, "yes it does")
    assert cf.base_stage(first) == cf.V_TALK
    second = decide(seq + [r(first)], "i tried talking")
    assert cf.base_stage(second) == cf.V_TALK and second != first
    third = decide(seq + [r(first), r(second)], "ok i can do that")
    assert cf.base_stage(third) == cf.C_TALK_OFFER


def test_move_order_differs_between_chats():
    orders = {tuple(cf.v19_rotation(cf.V19_TALK_MOVES, s)) for s in
              ("hi", "mann pareshan hai", "my boss", "exam fail", "wife", "paisa nahi")}
    assert len(orders) > 1


def test_offer_yes_gives_practice_then_plan_then_stay():
    seq = [GREET, r(cf.C_CONFIRM), r(cf.C_VERSE, VERSE), r("v_talk:step"), r("v_talk:tried"),
           r("c_talk_offer:1")]
    assert decide(seq, "haan batao") == cf.PRACTICE
    assert decide(seq + [r(cf.PRACTICE)], "kal subah") == cf.V_PLAN
    stay = decide(seq + [r(cf.PRACTICE), r(cf.V_PLAN)], "nothing will stop me")
    assert cf.base_stage(stay) == cf.V_STAY


def test_offer_no_keeps_talking_and_reoffers_once():
    seq = [GREET, r(cf.C_CONFIRM), r(cf.C_VERSE, VERSE), r("v_talk:step"), r("v_talk:tried"),
           r("c_talk_offer:0")]
    nt = decide(seq, "not now")
    assert cf.base_stage(nt) == cf.V_NOTALK
    three = seq + [r("v_notalk:reflect")] * 3
    assert cf.base_stage(decide(three, "ok")) == cf.C_TALK_OFFER
    after_second = three + [r("c_talk_offer:1"), r("v_notalk:step")] + [r("v_notalk:x")] * 5
    assert cf.base_stage(decide(after_second, "hmm")) == cf.V_NOTALK   # never a third offer


def test_remedy_ask_after_verse_gives_practice_at_once():
    seq = [GREET, r(cf.C_CONFIRM), r(cf.C_VERSE, VERSE)]
    assert decide(seq, "koi upay batao") == cf.PRACTICE


def test_verse_retried_once_when_passages_did_not_fit():
    seq = [GREET, r(cf.C_CONFIRM), r(cf.C_VERSE, "no verse here"), r("v_talk:reflect")]
    assert decide(seq, "my boss is still shouting") == cf.C_VERSE


def test_goodbye_anywhere():
    assert decide([GREET, r("v_ask:what")], "ok bye") == cf.C_CLOSE


def test_crisis_session_stays_open():
    assert decide([GREET, r(cf.SAFETY)], "hello") == cf.OPEN


# ── returning devotee ────────────────────────────────────────────────────────
def test_returning_better():
    assert decide([GREET], "it is much better now", card(relation="better"), returning=True) == cf.V_BETTER


def test_returning_better_then_nothing_new_stays():
    assert decide([GREET, r(cf.V_BETTER)], "no all good", card(), returning=True) == "v_stay:anything"


def test_returning_better_then_new_problem_understands():
    c = card("exam next week", relation="new")
    assert cf.base_stage(decide([GREET, r(cf.V_BETTER)], "exam is next week", c, returning=True)) == cf.V_ASK


def test_returning_same_problem_short_answer_asks_update():
    c = card("fight with wife", "wife", relation="same")
    assert decide([GREET], "same as before", c, returning=True) == "v_ask:update"


def test_returning_same_problem_goes_deeper_with_new_verse():
    c = card("fight with wife", "wife", relation="same")
    assert decide([GREET, r("v_ask:update")], "she still does not talk", c, returning=True) == "c_confirm:deepen"
    assert decide([GREET, r("v_ask:update"), r("c_confirm:deepen")], "yes", c, returning=True) == "c_verse:deepen"


def test_returning_new_problem_asks_at_most_two():
    c = card("lost job", relation="new")
    replies = [GREET, r("v_ask:who"), r("v_ask:want")]
    assert decide(replies, "hmm", c, returning=True) == cf.C_CONFIRM


# ── code-owned lines and the step instructions ───────────────────────────────
def test_offer_wording_rotates_and_check_line_is_fixed():
    lines = {_companion_fixed_line(f"c_talk_offer:{i}", "en") for i in range(3)}
    assert len(lines) == 3
    assert _companion_fixed_line("c_confirm:deepen", "hi-en") == "Kya yahi baat hai?"


def test_directives_carry_the_card():
    c = card("fight every day", "wife", "peace at home")
    assert "fight every day" in _v19_directive("v_ask:want", c, {})
    assert c["summary"] in _v19_directive(cf.C_CONFIRM, c, {})
    assert "Do NOT give that verse again" in _v19_directive(
        "c_verse:deepen", c, {"last_verse_ref": "Bhagavad Gita 2.47"})
    for stage in ("v_ask:what", "c_confirm", "c_verse", "v_talk:step", "v_notalk:tried",
                  "c_talk_offer:0", "practice", "v_plan", "v_stay:feel", "v_better", "c_close",
                  "c_find_choices", "c_find_ask_first", "open"):
        assert _v19_directive(stage, c, {}).strip()


def test_card_parser():
    raw = 'Sure: {"what": "failed exam", "who": "no one else", "want": "", "summary": "You failed", "relation": "none"}'
    assert _parse_card(raw)["who"] == "no one else"
    assert _parse_card('{"what": "", "summary": "x"}')["summary"] == ""   # no what → no summary
    assert _parse_card("not json") is None
