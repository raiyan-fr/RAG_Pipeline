"""V20 flow (Aryaman's drawing, 2026-10-08): chat_flow.decide_v20_stage.

Each test is one moment in a conversation: the god's earlier replies (with the
stage code recorded on them), the devotee's new message, and the problem card.
"""
import pytest

from app.services import chat_flow as cf
from app.services.llm import _companion_fixed_line, _parse_card, _v20_note

SEED = "mann pareshan hai"
VERSE = "I told Arjun —\n> कर्मण्येवाधिकारस्ते\n> — Bhagavad Gita 2.47\n\"Your right is to the work.\"\n\nThis means…"


def r(stage, content="..."):
    return {"stage": stage, "content": content}


def card(what="", who="", when=""):
    return {"what": what, "who": who, "when": when, "summary": f"You {what}" if what else ""}


def decide(replies, query, c=None):
    return cf.decide_v20_stage(replies, query, c, SEED)


GREET = r(None, "How are you feeling today?")


# ── understand: the card gates the verse ─────────────────────────────────────
def test_first_question_is_the_gentle_invitation():
    assert decide([GREET], "not good, very sad", card()) == "v_ask:invite"


def test_then_only_the_missing_boxes_once_each_what_who_when():
    # Aryaman, 2026-10-08: what, who and when before the verse; a senior → what you call them.
    assert decide([GREET, r("v_ask:invite")], "i lost my job", card("lost his job")) == "v_ask:who"
    # what, who and when first; the name question only if there is room in the 4
    assert decide([GREET, r("v_ask:invite"), r("v_ask:who")], "my manager",
                  card("lost his job", "manager")) == "v_ask:when"
    assert decide([GREET, r("v_ask:invite"), r("v_ask:who"), r("v_ask:when")], "last friday",
                  card("lost his job", "manager", "last friday")) == cf.C_CONFIRM
    assert decide([GREET, r("v_ask:invite")], "my manager, last friday",
                  card("lost his job", "manager", "last friday")) == "v_ask:callname"


def test_full_story_in_one_message_goes_straight_to_check():
    full = card("lost his job", "Sharma sir", "last friday")
    assert decide([GREET], "Sharma sir let me go last friday", full) == cf.C_CONFIRM


def test_dont_know_never_restarts_the_questions():
    # Live Preview: "i lost my job" → "i dont know" got "work, home, health…?".
    c = card("lost his job", "no one else")
    out = decide([GREET, r("v_ask:invite"), r("v_ask:when")], "i dont know", c)
    assert out == cf.C_CONFIRM and out != cf.C_FIND_CHOICES


def test_no_options_or_choices_step_in_v20():
    assert decide([GREET], "pata nahi", card()) == "v_ask:invite"
    assert decide([GREET, r("v_ask:invite")], "pata nahi", card()) == "v_ask:what"


def test_question_cap_forces_the_check():
    replies = [GREET, r("v_ask:invite"), r("v_ask:what"), r("v_ask:who")]
    assert decide(replies, "hmm just bad", card()) == cf.C_CONFIRM


def test_never_more_than_four_questions_before_the_verse():
    replies = [GREET, r("v_ask:invite"), r("v_ask:what"), r("v_ask:who"), r(cf.C_CONFIRM)]
    assert decide(replies, "no", card("x")) == cf.C_VERSE


def test_check_that_asked_its_own_question_goes_to_verse_not_a_second_check():
    replies = [GREET, r("v_ask:invite"), r(cf.C_CLARIFY)]
    assert decide(replies, "building up", card("failing business")) == cf.C_VERSE


def test_a_verse_slipped_in_early_counts_as_the_verse():
    # Live Preview 2026-10-08: Gita 3.8 inside the check, then Gita 2.47 — two verses.
    replies = [GREET, r("v_ask:invite"), r(cf.C_CLARIFY, VERSE)]
    assert cf.base_stage(decide(replies, "haan, apply karunga", card("x"))) == cf.V_TALK


def test_remedy_before_problem():
    assert decide([GREET], "just tell me a mantra", card()) == cf.C_FIND_ASK_FIRST


def test_helper_failure_falls_back_and_never_stalls():
    assert decide([GREET], "sad", None) == "v_ask:invite"
    assert decide([GREET], "my boss shouts at me in front of everyone", None) == cf.C_CONFIRM


# ── the check ────────────────────────────────────────────────────────────────
def test_yes_at_check_gives_verse():
    assert decide([GREET, r(cf.C_CONFIRM)], "haan", card("x", "y", "z")) == cf.C_VERSE


def test_bare_no_asks_what_was_missed():
    assert decide([GREET, r(cf.C_CONFIRM)], "no", card("x")) == "v_ask:missed"


def test_no_with_correction_checks_again_within_the_cap():
    c = card("x")
    assert decide([GREET, r(cf.C_CONFIRM)], "no it is about my father not my wife", c) == cf.C_CONFIRM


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
    orders = {tuple(cf.v20_rotation(cf.V20_TALK_MOVES, s)) for s in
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


# ── code-owned lines and the step instructions ───────────────────────────────
def test_offer_wording_rotates_and_check_line_is_fixed():
    lines = {_companion_fixed_line(f"c_talk_offer:{i}", "en") for i in range(3)}
    assert len(lines) == 3
    assert _companion_fixed_line("c_confirm", "hi-en") == "Kya yahi baat hai?"


def test_notes_carry_the_card_and_no_voice_of_their_own():
    from app.services import llm
    c = card("fight every day", "wife", "peace at home")
    assert "fight every day" in _v20_note("v_ask:when", c)
    assert c["summary"] in _v20_note(cf.C_CONFIRM, c)
    # the offer and practice steps are Companion's (V17) own instructions; the verse
    # step is V20's own since 2026-10-08 (the god's promise + what they want to happen)
    assert _v20_note(cf.C_VERSE, c) == llm._V20_VERSE_NOTE
    assert _v20_note("c_talk_offer:1", c) == llm._STAGE_DIRECTIVES[cf.OFFER]
    assert _v20_note(cf.PRACTICE, c) == llm._STAGE_DIRECTIVES[cf.PRACTICE]
    for stage in ("v_ask:what", "c_confirm", "c_verse", "v_talk:step", "v_notalk:tried",
                  "c_talk_offer:0", "practice", "v_plan", "v_stay:feel", "c_close",
                  "c_find_choices", "c_find_ask_first", "open"):
        assert _v20_note(stage, c).strip()


def test_v20_uses_companion_prompts():
    from app.services import prompt_defaults as pd
    assert pd.V20_SYSTEM_PROMPT == pd.V17_SYSTEM_PROMPT
    assert pd.V20_GREETING_TEMPLATE == pd.V17_GREETING_TEMPLATE


def test_card_parser():
    raw = 'Sure: {"what": "failed exam", "who": "no one else", "want": "", "summary": "You failed"}'
    assert _parse_card(raw)["who"] == "no one else"
    assert _parse_card('{"what": "", "summary": "x"}')["summary"] == ""   # no what → no summary
    assert _parse_card("not json") is None


def test_plain_short_english_is_english():
    from app.services.llm import _plain_english
    assert _plain_english("not good") and _plain_english("am sad")
    assert not _plain_english("mann nahi lag raha") and not _plain_english("kya karu")


# ── specific to THEIR problem (Aryaman, 2026-10-08: "I am not here for generic advice") ─
def test_specific_notes_carry_their_words_and_the_real_verse():
    from app.services.llm import _given_verse, _v20_specific_notes
    hist = [
        {"role": "user", "content": "trying to sell my app, no buyer closes"},
        {"role": "assistant", "content": "I told Arjun —\n> कर्मण्येवाधिकारस्ते\n> — Bhagavad Gita 2.47\n"
                                         "\"Your right is to your work alone, never to its fruits.\"\n\nYou built it."},
    ]
    assert _given_verse(hist) == "Your right is to your work alone, never to its fruits."
    c = card("trying to sell his app", "buyers", "a buyer to close")
    after = _v20_specific_notes("v_talk:step", None, hist, "the second buyer")
    assert '"the second buyer"' in after and "sell my app" in after          # their words
    assert "could be said to anyone else" in after                          # advice self-check
    assert "Your right is to your work alone" in after                      # the real verse
    verse_turn = _v20_specific_notes(cf.C_VERSE, c, hist[:1], "yes")
    assert "trying to sell his app" in verse_turn and "anyone else's problem" in verse_turn
    ask = _v20_specific_notes("v_ask:who", c, hist[:1], "work")
    assert "THEIR DETAILS" in ask and "could be said to anyone else" not in ask


def test_specific_notes_have_no_example_sentences_to_copy():
    from app.services import llm
    for note in (llm._V20_DETAILS_NOTE, llm._V20_ADVICE_NOTE, llm._V20_VERSE_TIE_NOTE,
                 llm._V20_VERSE_FIT_NOTE):
        assert "e.g." not in note and "for example" not in note.lower()


# ── People — HARD RULES (Aryaman, 2026-10-08) ────────────────────────────────
@pytest.mark.parametrize("who,expected", [
    ("friend", "name"), ("my friend", "name"), ("girlfriend", "name"), ("colleague", "name"),
    ("दोस्त", "name"), ("उसका दोस्त", "name"),
    ("manager", "callname"), ("boss", "callname"), ("teacher", "callname"),
    ("mother", None), ("wife", None), ("papa", None), ("mother-in-law", None), ("माँ", None),
    ("friend Rahul", None), ("Sharma sir", None), ("Raju bhaiya", None), ("no one else", None), ("", None),
])
def test_who_decides_the_name_question(who, expected):
    assert cf.v20_name_question({"who": who}) == expected


def test_friend_gets_a_name_question_right_after_who():
    c = card("betrayed by friend", "friend", "last week")
    assert decide([GREET, r("v_ask:invite")], "my friend betrayed me last week", c) == "v_ask:name"


def test_senior_gets_what_do_you_call_them():
    c = card("fired", "manager", "last friday")
    assert decide([GREET, r("v_ask:invite")], "my manager fired me last friday", c) == "v_ask:callname"


def test_family_is_never_asked_a_name():
    c = card("mother is sick", "mother", "since monday")
    assert decide([GREET, r("v_ask:invite")], "my mother is sick since monday", c) == cf.C_CONFIRM


def test_name_asked_once_then_moves_on():
    c = card("fired", "manager", "last friday")
    assert decide([GREET, r("v_ask:invite"), r("v_ask:callname")], "dont know", c) == cf.C_CONFIRM


# Aryaman 2026-10-09: choices feel natural once the problem is named; before that,
# one open question (a guess puts words in their mouth).
def test_choices_only_once_the_problem_is_named():
    open_note = _v20_note("v_ask:invite", None)
    assert "no choices and no guesses" in open_note
    assert "choice of two" not in open_note
    vague = _v20_note("v_ask:what", {"what": "", "who": "", "when": "", "summary": ""})
    assert "no choices and no guesses" in vague
    named = _v20_note("v_ask:when", card("career worry, govt job", "", ""))
    assert "may offer a choice of two" in named
    assert "no choices and no guesses" not in named
    assert "never offer options" not in named and "never offer options" not in open_note
    none_what = _v20_note("v_ask:who", {"what": None})
    assert "no choices and no guesses" in none_what
