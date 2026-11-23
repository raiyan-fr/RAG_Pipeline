"""V21 (Aryaman 2026-10-09): every reply to the practice offer is sorted by code, and a
misspelt role word ("frien") still gets the name question. V20 is unchanged."""
import pytest

from app.services import chat_flow as cf
from app.services import llm

SEED = "fight with my friend"
_AFTER_OFFER = [
    {"stage": cf.C_VERSE, "content": "> श्लोक\n> — Devi Gita 1.56\n\"I lift my devotees.\""},
    {"stage": "v_talk:reflect", "content": "Are you waiting for him to reach out?"},
    {"stage": "v_talk:step", "content": "Send him one plain text."},
    {"stage": "c_talk_offer:1", "content": "There is something you can do each day for this. Shall I tell you?"},
]


@pytest.mark.parametrize("reply,kind", [
    # clear yes / asks for it
    ("yes", "yes"), ("okay", "yes"), ("haan batao", "yes"), ("hn", "yes"), ("हाँ", "yes"),
    ("koi upay batao", "yes"), ("give me a mantra", "yes"),
    # curious — they want to hear it (the Live Preview case: "what ?")
    ("what ?", "yes"), ("what is it?", "yes"), ("tell me", "yes"), ("kya?", "yes"),
    ("kya hai", "yes"), ("kaunsa?", "yes"), ("matlab?", "yes"), ("क्या है?", "yes"),
    # effort questions
    ("is it hard?", "yes"), ("how long does it take", "yes"), ("kitna time lagega", "yes"),
    ("mushkil hai kya", "yes"),
    # unsure / thanks
    ("maybe", "unsure"), ("hmm", "unsure"), ("i dont know", "unsure"), ("pata nahi", "unsure"),
    ("dekhte hain", "unsure"), ("shayad", "unsure"), ("thank you", "unsure"), ("thanks maa", "unsure"),
    ("dhanyavad", "unsure"), ("शायद", "unsure"),
    # clear no
    ("no", "no"), ("not now", "no"), ("nahi", "no"), ("abhi nahi", "no"), ("rehne do", "no"),
    ("नहीं", "no"),
    # keeps talking about the problem
    ("he still has not replied to my message and I feel bad about it", "other"),
    ("woh abhi bhi gussa hai mujhse aur baat nahi karna chahta hai bilkul", "other"),
])
def test_offer_reply_is_sorted(reply, kind):
    assert cf.v21_offer_reply(reply) == kind


def _next(query, replies=_AFTER_OFFER, v21=True):
    return cf.decide_v20_stage(replies, query, None, SEED, v21=v21)


def test_curious_what_gets_the_practice_on_v21_only():
    assert _next("what ?") == cf.PRACTICE
    assert cf.base_stage(_next("what ?", v21=False)) == cf.V_NOTALK      # V20 unchanged


def test_unsure_gets_the_explained_offer_once_then_counts_as_no():
    first = _next("maybe")
    assert first == "c_talk_offer:1x"
    assert llm._companion_fixed_line(first, "en").startswith("It is a simple solution or mantra")
    assert "Shall I tell you?" in llm._companion_fixed_line(first, "en")
    assert llm._companion_fixed_line(first, "hi-en").endswith("Bataun?")
    again = _AFTER_OFFER + [{"stage": first, "content": "It is a simple practice… Shall I tell you?"}]
    assert cf.base_stage(_next("hmm", again)) == cf.V_NOTALK
    assert _next("haan", again) == cf.PRACTICE


def test_clear_no_is_a_decline():
    assert cf.base_stage(_next("abhi nahi")) == cf.V_NOTALK


def test_keeps_talking_is_not_a_decline_and_offer_returns_after_two():
    talk = "he still has not replied to my message and I feel bad about it"
    s1 = _next(talk)
    assert cf.base_stage(s1) == cf.V_WAIT
    r1 = _AFTER_OFFER + [{"stage": s1, "content": "Give him time."}]
    s2 = _next("ok he might be busy with work these days", r1)
    assert cf.base_stage(s2) == cf.V_WAIT
    r2 = r1 + [{"stage": s2, "content": "Then wait a day."}]
    s3 = _next("yes I will wait for him then and see", r2)
    assert cf.base_stage(s3) == cf.C_TALK_OFFER and not s3.endswith("x")


def test_wait_step_note_keeps_helping_without_practice():
    note = llm._v20_note("v_wait:step", None)
    assert "answered your practice offer with something else" in note
    assert "No practice yet" in note and "no new verse" in note


@pytest.mark.parametrize("who", ["frien", "frnd", "freind", "friend", "my frien", "collegue", "best frnd"])
def test_misspelt_friend_gets_the_name_question_on_v21(who):
    card = {"what": "fight with " + who, "who": who, "when": "today", "summary": "x"}
    assert cf.v20_name_question(card, v21=True) == "name"


def test_v20_name_question_unchanged_and_real_names_kept():
    assert cf.v20_name_question({"who": "frien"}) is None                  # V20 as before
    assert cf.v20_name_question({"who": "Rahul"}, v21=True) is None        # a real name
    assert cf.v20_name_question({"who": "friend Rahul"}, v21=True) is None
    assert cf.v20_name_question({"who": "mummy"}, v21=True) is None        # family: never


def test_frien_chat_asks_the_name_before_the_check():
    replies = [{"stage": "v_ask:invite", "content": "What has made your heart so heavy today?"},
               {"stage": "v_ask:when", "content": "Did this happen just today?"}]
    card = {"what": "fight with frien", "who": "frien", "when": "today", "summary": "x"}
    assert cf.decide_v20_stage(replies, "today", card, "i am sad", v21=True) == "v_ask:name"
    assert cf.decide_v20_stage(replies, "today", card, "i am sad") == cf.C_CONFIRM   # V20


# Aryaman 2026-10-09: two testers felt the "So <problem>. Is that right?" check was
# parroting. V21 has no check: once the problem is understood, the verse comes.
@pytest.mark.parametrize("replies,query,card", [
    ([{"stage": "v_ask:invite", "content": "Tell me everything."},
      {"stage": "v_ask:when", "content": "When did it happen?"}],
     "today", {"what": "fight with my wife", "who": "wife", "when": "today", "summary": "x"}),
    ([{"stage": "v_ask:invite", "content": "Tell me everything."}],
     "my boss shouted at me in front of everyone yesterday at work",
     {"what": "boss shouted", "who": "boss Verma sir", "when": "yesterday", "summary": "x"}),
    ([{"stage": "v_ask:invite", "content": "Tell me everything."}], "naukri chali gayi kal", None),
])
def test_v21_goes_to_the_verse_instead_of_the_check(replies, query, card):
    assert cf.decide_v20_stage(replies, query, card, "seed", v21=True) == cf.C_VERSE


def test_v20_still_checks():
    replies = [{"stage": "v_ask:invite", "content": "Tell me everything."},
               {"stage": "v_ask:when", "content": "When did it happen?"}]
    card = {"what": "fight with my wife", "who": "wife", "when": "today", "summary": "x"}
    assert cf.decide_v20_stage(replies, "today", card, "seed") == cf.C_CONFIRM


def test_offer_names_a_solution_or_a_mantra_never_a_puja():
    """Owner 23 Nov: upay = "solution" in English, never "practice" or "chant"; "puja" is kept
    for when the chat can offer a Tirth puja booking."""
    lines = [*llm._LIGHT_OFFER_LINES.values(), *llm._V21_OFFER_EXPLAIN.values(),
             *(t for ls in llm._V20_OFFER_LINES.values() for t in ls),
             *llm._COMPANION_FIXED_LINES[llm.chat_flow.C_TALK_OFFER].values()]
    for t in lines:
        low = t.lower()
        assert not any(w in low for w in ("puja", "पूजा", "practice", "chant")), t
        assert any(w in low for w in ("solution", "upay", "उपाय")) and any(w in low for w in ("mantra", "मंत्र")), t
