"""V20 reads English, Hinglish and Hindi alike, typos included (Aryaman, 2026-10-08:
testers chatting in Hinglish got a different flow). Same meaning → same step,
whatever the language or spelling."""
import pytest

from app.services import chat_flow as cf

CASES = {
    "yes": {
        "en": ["yes", "yes please", "ok tell me", "sure", "yess", "yea", "ya tell"],
        "hinglish": ["haan", "haan batao", "ha", "hn", "haanji", "bata do", "kar lunga", "theek hai batao",
                     "han bilkul", "batao na", "hnji"],
        "hindi": ["हाँ", "हां बताओ", "जी हाँ", "बताइए", "ठीक है", "हाँ जी"],
    },
    "no": {
        "en": ["no", "not now", "nope", "no thats not it", "nah", "noo"],
        "hinglish": ["nahi", "nhi", "abhi nahi", "nahi aisa nahi hai", "na", "rehne do", "mat batao"],
        "hindi": ["नहीं", "अभी नहीं", "ऐसा नहीं है", "रहने दो"],
    },
    "dont_know": {
        "en": ["i dont know", "idk", "not sure", "dunno", "i don't know"],
        "hinglish": ["pata nahi", "pta nhi", "nahi pata", "malum nahi", "pata ni", "kya pata"],
        "hindi": ["पता नहीं", "मालूम नहीं", "क्या पता"],
    },
    "advice": {   # asking for advice — must NOT jump to the practice
        "en": ["what should i do", "what do i do now", "help me", "wht shud i do"],
        "hinglish": ["ab kya karu", "kya karun", "kya kru", "kuch batao", "kya karna chahiye", "kya krun"],
        "hindi": ["अब क्या करूँ", "क्या करूं", "मुझे क्या करना चाहिए"],
    },
    "practice": {  # an explicit ask for a practice
        "en": ["give me a mantra", "any remedy", "tell me a puja"],
        "hinglish": ["koi upay batao", "mantra batao", "puja batao", "upaay", "koi mantr"],
        "hindi": ["कोई उपाय बताओ", "मंत्र बताओ", "पूजा बताइए"],
    },
    "goodbye": {
        "en": ["bye", "good night", "gn", "byee", "ok bye"],
        "hinglish": ["chalta hoon", "chalti hu", "alvida", "shubh ratri", "chalo bye"],
        "hindi": ["अलविदा", "शुभ रात्रि", "चलता हूँ"],
    },
}
CHECK = {
    "yes": lambda t: cf.v20_is_yes(t) and not cf.v20_is_no(t),
    "no": cf.v20_is_no,
    "dont_know": cf.v20_is_dont_know,
    "advice": lambda t: not cf.v20_asks_practice(t),
    "practice": cf.v20_asks_practice,
    "goodbye": cf.v20_is_goodbye,
}


@pytest.mark.parametrize("intent,lang,msg", [
    (intent, lang, m) for intent, langs in CASES.items() for lang, msgs in langs.items() for m in msgs
])
def test_every_language_and_spelling_is_read_the_same(intent, lang, msg):
    assert CHECK[intent](msg), f"{lang}: {msg!r} not read as {intent}"


def test_no_one_and_problem_sentences_are_not_a_no():
    for t in ("no one talks to me", "nobody calls me", "i lost my job yesterday"):
        assert not cf.v20_is_no(t)


VERSE = "I told Arjun —\n> कर्मण्येवाधिकारस्ते\n> — Bhagavad Gita 2.47\n\"Your right is to the work.\"\n\nThis means…"


def _r(stage, content="..."):
    return {"stage": stage, "content": content}


@pytest.mark.parametrize("lang", ["en", "hinglish", "hindi"])
def test_asking_what_to_do_after_the_verse_is_advice_not_the_practice(lang):
    # Aryaman, 2026-10-08: "a lot of times after the verse, a practice is offered directly".
    replies = [_r(None), _r("v_ask:invite"), _r(cf.C_CONFIRM), _r(cf.C_VERSE, VERSE)]
    for msg in CASES["advice"][lang]:
        assert cf.base_stage(cf.decide_v20_stage(replies, msg, None, "seed")) == cf.V_TALK, msg


@pytest.mark.parametrize("lang", ["en", "hinglish", "hindi"])
def test_same_flow_in_every_language(lang):
    """One conversation, three languages: the steps must be identical."""
    say = {
        "en": ["yes", "i dont know", "yes please"],
        "hinglish": ["hn", "pata ni", "bata do"],
        "hindi": ["हाँ", "पता नहीं", "बताइए"],
    }[lang]
    card = {"what": "lost his job", "who": "manager", "when": "last friday", "summary": "x"}
    base = [_r(None), _r("v_ask:invite")]
    # the check → yes → the verse
    assert cf.decide_v20_stage(base + [_r(cf.C_CONFIRM)], say[0], card, "s") == cf.C_VERSE
    # after the verse a "don't know" keeps talking, it never jumps ahead
    after = base + [_r(cf.C_CONFIRM), _r(cf.C_VERSE, VERSE)]
    assert cf.base_stage(cf.decide_v20_stage(after, say[1], None, "s")) == cf.V_TALK
    # yes to the offer → the practice
    offered = after + [_r("v_talk:reflect"), _r("v_talk:step"), _r("c_talk_offer:0")]
    assert cf.decide_v20_stage(offered, say[2], None, "s") == cf.PRACTICE
