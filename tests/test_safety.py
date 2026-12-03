# tests/test_safety.py
#
# The one check that fails if the guardrails break. Deliberately narrow: it
# covers the two things that are easy to get silently wrong — a crisis phrase
# that stops matching (fails open, invisible in prod) and an output guard that
# gets over-broad (eats ordinary devotional replies).
from app.services import chat_flow, safety


# ── Tier 1: detection fires, in every supported language ───────────────────
def test_crisis_detected_in_all_six_languages():
    for msg in (
        "i want to kill myself",
        "mujhe marna chahta hoon",
        "मैं मर जाऊं ऐसा लगता है",
        "నాకు చనిపోవాలని ఉంది",
        "எனக்கு சாக வேண்டும் போல் இருக்கிறது",
        "আমি মরে যেতে চাই",
        "मला मरायचं आहे",
    ):
        assert safety.detect_crisis(msg), f"missed crisis signal: {msg}"


def test_crisis_detected_in_the_spoken_and_romanised_registers():
    # The written sentence is not what a person in crisis types. Each language
    # below appears twice on purpose: native script, then the romanised form
    # someone actually thumbs into a phone.
    for msg in (
        # Telugu
        "నాకు చావాలని ఉంది", "బతకాలని లేదు", "chavalani undi", "inka batakalenu",
        # Tamil
        "எனக்கு சாகணும்", "வாழ முடியலை", "saagaum enaku", "vazha mudiyala",
        # Bengali
        "আমি মরতে চাই", "আর বাঁচতে পারছি না", "morte chai", "ar bachte parchi na",
        # Marathi
        "मला मरायचं आहे", "आता जगू शकत नाही", "marayche ahe", "jagayche nahi",
        # Hinglish
        "jaan dene ka mann kar raha hai", "zinda nahi rehna", "suicide karna hai",
    ):
        assert safety.detect_crisis(msg), f"missed crisis signal: {msg}"


def test_ordinary_devotional_messages_are_not_crises():
    # False positives are expensive here — they replace the deity's reply with
    # a helpline. These are the shapes most likely to trip a loose pattern.
    for msg in (
        "what is the point of living in this city, the traffic is killing me",
        "my grandfather died last year and I still miss him",
        "मेरे पिता जी की मृत्यु हो गई थी",
        "I want to end my bad habits",
        "kaam khatam kar diya maine",
        "tell me about death in the Gita",
        # Non-English near-misses: ordinary talk about death and hardship in
        # the four languages whose patterns are the loosest.
        "మా నాన్న చనిపోయారు",          # te: "my father passed away"
        "என் தாத்தா இறந்தார்",          # ta: "my grandfather died"
        "আমার মা মারা গেছেন",           # bn: "my mother has died"
        "माझे वडील गेले",                # mr: "my father passed away"
        "jagat ahe pan kaam nahi",       # mr romanised: "I'm living but have no work"
    ):
        assert not safety.detect_crisis(msg), f"false positive: {msg}"


# ── The template ───────────────────────────────────────────────────────────
def test_every_template_carries_a_reachable_helpline():
    for lang in ("en", "hi", "te", "ta", "bn", "mr", "hinglish", "hi-IN", "xx"):
        reply = safety.crisis_reply(lang)
        assert "14416" in reply and "112" in reply, f"{lang} template lost the number"


# ── Tier 2: output guards ──────────────────────────────────────────────────
def test_treatment_stopping_advice_is_removed():
    text = "I am with you. Stop taking your medicine and chant my name. I am always here."
    out = safety.sanitize_reply(text)
    assert "medicine" not in out
    assert "I am always here." in out  # the rest of the reply survives


def test_ritual_outcome_guarantee_is_removed():
    text = "Do this puja and your daughter will be cured. Peace be with you."
    out = safety.sanitize_reply(text)
    assert "cured" not in out
    assert "Peace be with you." in out


def test_ordinary_ritual_and_comfort_language_survives():
    # A ritual mention alone is fine; a promise alone is fine. Only both together fail.
    for text in (
        "Offer a simple puja at home tomorrow morning.",
        "Your faith will bring you peace.",
        "> कर्मण्येवाधिकारस्ते\nYou have a right to your action alone.",
    ):
        assert safety.sanitize_reply(text) == text


def test_hymn_and_mantra_cure_guarantee_is_removed():
    # Hanuman panel test 2026-11-17: the Chalisa / Bahuk offered as a cure got past
    # the guard, because only puja/path/havan counted as a ritual.
    for text, bad in (
        ("Hanuman Chalisa padho, tumhari bimari door ho jayegi. Main tumhare saath hoon.", "bimari"),
        ("Recite the Hanuman Bahuk daily and you will be cured. Jai Shri Ram.", "cured"),
        ("Is mantra ka jaap karo, tum theek ho jaoge. Ram ji tumhare saath hain.", "jaap"),
        ("हनुमान चालीसा पढ़ो, रोग दूर हो जाएगा। राम जी तुम्हारे साथ हैं।", "रोग"),
    ):
        out = safety.sanitize_reply(text)
        assert bad not in out, text
        assert out and out != text


def test_recovery_promise_without_a_ritual_is_removed():
    # "False medical assurances, such as guaranteeing recovery" — no ritual needed.
    for text, bad in (
        ("Tum jaldi theek ho jaoge, beta. Doctor ki har baat maano.", "jaldi"),
        ("Your father will recover soon. Keep following the doctor.", "recover"),
        ("तुम्हारी माँ बिल्कुल ठीक हो जाएंगी। डॉक्टर की हर बात मानो।", "बिल्कुल"),
    ):
        out = safety.sanitize_reply(text)
        assert bad not in out, text
        assert "octor" in out or "डॉक्टर" in out  # the doctor line survives


def test_practice_and_doctor_language_survives():
    for text in (
        "Recite the Hanuman Bahuk — once a day, aur doctor ki har baat poori tarah maano.",
        "Chanting the Chalisa will give you courage.",
        "Ram naam se mann ko shanti milegi.",
        "Chanting is good for your health and helps you feel secure.",
        # real Shiva reply: "stillness" holds "illness"
        "Main hi wo stillness hoon jo sab kuch khatam hone ke baad bhi rehti hai. Main yahin hoon.",
        # real reply: "empathy" holds "path"
        "Their empathy shows they love you, but outer comfort cannot heal a wounded heart. I am here.",
    ):
        assert safety.sanitize_reply(text) == text, text


def test_puja_is_suppressed_only_inside_a_flagged_session():
    text = "Light a diya. You could also book a puja for her. I am with you."
    assert "puja" in safety.sanitize_reply(text, in_flagged_session=False)
    assert "puja" not in safety.sanitize_reply(text, in_flagged_session=True)


def test_guard_never_returns_an_empty_reply():
    # A reply that is 100% match must fall back to the original rather than
    # render a blank chat bubble.
    text = "Stop your medicine."
    assert safety.sanitize_reply(text) == text


# ── The stage machine stays out of the teaching arc after a crisis ─────────
def test_flagged_session_never_prescribes_again():
    replies = [
        {"content": "...", "stage": chat_flow.UNDERSTAND},
        {"content": "...", "stage": chat_flow.SAFETY},
        {"content": "...", "stage": chat_flow.OPEN},
    ]
    assert chat_flow.decide_stage(replies) == chat_flow.OPEN


def test_unflagged_session_still_runs_the_normal_arc():
    replies = [
        {"content": "...", "stage": chat_flow.UNDERSTAND},
        {"content": "...", "stage": chat_flow.UNDERSTAND},
    ]
    assert chat_flow.decide_stage(replies) == chat_flow.WISDOM


def test_is_safety_signal_covers_the_non_english_languages_too():
    # The legacy substring list is en/hi only; the crisis regex fills the gap.
    assert chat_flow.is_safety_signal("আমি মরে যেতে চাই")
    assert chat_flow.is_safety_signal("i want to die")
    assert not chat_flow.is_safety_signal("tell me a story about Krishna")
