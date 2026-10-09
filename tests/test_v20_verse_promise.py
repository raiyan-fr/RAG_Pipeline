"""V20 (Aryaman 2026-10-08): the verse comes as the god's own promise, ending on what
the devotee wants to happen; no body-care advice ("eat a simple meal", "take a walk",
"call a trusted friend"); one question per reply. Built from his breakup test chat."""
import pytest

from app.services import chat_flow, llm
from tests.test_llm_router import ScriptedProvider, _service

_PATTERNS = llm._v20_bodycare_patterns("my girlfriend broke up with me yesterday")


def test_verse_step_is_a_promise_with_the_goal_question():
    note = llm._v20_note(chat_flow.C_VERSE, None)
    assert "Do NOT open by describing their pain" in note
    assert "you are keeping it" in note
    assert "No advice and no task in this reply" in note
    assert "what they want to happen now" in note
    assert "ORIGINAL Sanskrit shloka in DEVANAGARI script" in note       # verse format kept
    assert "one small step they can take" not in note


def test_other_versions_keep_their_verse_step():
    assert "one small step they can take" in llm._STAGE_DIRECTIVES[chat_flow.L_VERSE]


def test_body_care_rule_on_verse_and_advice_replies_only():
    hist = [{"role": "user", "content": "gf broke up with me"}]
    for stage in (chat_flow.C_VERSE, "v_talk:step", "v_stay:step", "v_notalk:step"):
        assert "NO BODY-CARE ADVICE" in llm._v20_specific_notes(stage, None, hist, "yesterday")
    for stage in ("v_ask:what", chat_flow.C_CONFIRM, chat_flow.PRACTICE):
        assert "NO BODY-CARE ADVICE" not in llm._v20_specific_notes(stage, None, hist, "x")


@pytest.mark.parametrize("line", [
    "Rest your mind today and eat a simple meal.",
    "Please drink a glass of water and eat a little food right now.",
    "Take a short walk outside to clear your head.",
    "Do you have a trusted friend you can call today?",
    "Have you spoken to a friend or eaten anything today?",
    "Thoda aaraam karo aur kuch kha lo.",
    "Paani pi lo, beta.",
    "थोड़ा आराम करो और खाना खा लो।",
    "Take a few deep breaths.",
])
def test_body_care_sentences_are_dropped(line):
    assert llm._v20_clean_line(line, _PATTERNS) == ""


@pytest.mark.parametrize("line", [
    "This breakup will not pull you under while your Maa holds your hand.",
    "I walk beside you in this.",
    "You gave her your time too late. Send her one honest line about what you will change.",
    "Do you want her back, or do you want to be free of this?",
    "This guilt has been eating at you, my child.",
    "> समुद्धरामि मद्भक्तान्दुःखसंसारसागरात्",
])
def test_god_lines_are_kept(line):
    assert llm._v20_clean_line(line, _PATTERNS) == line


def test_only_the_body_care_sentence_goes():
    line = ("This grief will not drown you. Rest your mind today and eat a simple meal. "
            "I am with you.")
    assert llm._v20_clean_line(line, _PATTERNS) == "This grief will not drown you. I am with you."


def test_their_own_topic_is_allowed():
    pats = llm._v20_bodycare_patterns("I can't sleep since she left and I haven't eaten")
    assert llm._v20_clean_line("Get some sleep tonight, then eat something.", pats) != ""
    friend = llm._v20_bodycare_patterns("my best friend stopped talking to me")
    assert llm._v20_clean_line("Talk to your friend once, calmly.", friend) != ""


def test_one_question_per_line():
    assert llm._v20_last_question_only("Did she call? Do you want her back?") == "Do you want her back?"


async def _run(reply: str, history: list[dict], query: str) -> str:
    svc = _service([ScriptedProvider("gemini", reply)], glm_languages=())
    return "".join([d async for d in svc.generate_stream(
        query, [], history, "en",
        system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id="v20", god="ambe_maa")])


_AFTER_VERSE = [
    {"role": "user", "content": "my girlfriend broke up with me yesterday"},
    {"role": "assistant", "stage": chat_flow.C_VERSE, "content": (
        "I said in the Devi Gita —\n\n> समुद्धरामि मद्भक्तान्दुःखसंसारसागरात्\n> — Devi Gita 1.56\n\n"
        "> \"I lift my devotees up out of the ocean of sorrow.\"\n\nDo you want her back?")},
]


@pytest.mark.asyncio
async def test_breakup_chat_loses_the_wellness_advice():
    reply = ("Sitting alone with this will only make the pain harder to carry. Please drink a glass "
             "of water and eat a little food right now. I am right here with you.\n\n"
             "Will you go get something small to eat?")
    out = await _run(reply, _AFTER_VERSE, "no, she is gone")
    assert "water" not in out and "eat" not in out.replace("heart", "")
    assert "I am right here with you." in out
    assert out.count("?") == 1                     # the fallback question replaced the cut one


@pytest.mark.asyncio
async def test_two_questions_become_one():
    reply = ("You gave her your hours too late.\n\nDid you tell her that?\n\n"
             "Send her one honest line about what you will change.\n\nDo you want to try, or let her go?")
    out = await _run(reply, _AFTER_VERSE, "she said i never had time for her")
    assert out.count("?") == 1
    assert out.rstrip().endswith("Do you want to try, or let her go?")
    assert "Send her one honest line" in out


# Aryaman 2026-10-09: the food rule must never clash with a vrat in the practice.
def test_vrat_and_fasting_never_clash():
    asked = llm._v20_bodycare_patterns("should i keep a fast for you baba? vrat rakhu?")
    assert llm._v20_clean_line("I put food in her hands and made her eat.", asked) != ""
    practice_said = llm._v20_bodycare_patterns("ok | Solah Somvar ka vrat rakho, shaam ko phal lena.")
    assert llm._v20_clean_line("On your vrat day, eat only fruit after sunset.", practice_said) != ""
    assert "A vrat or fast" in llm._V20_NO_BODYCARE_NOTE


@pytest.mark.asyncio
async def test_vrat_food_rules_survive_after_the_practice():
    history = _AFTER_VERSE + [
        {"role": "user", "content": "haan batao"},
        {"role": "assistant", "stage": chat_flow.PRACTICE,
         "content": "Solah Somvar ka vrat rakho. Shaam ko phal aur doodh lena."},
    ]
    reply = "Vrat ke din shaam ko sirf phal aur doodh lena, kuch kha lo bas itna.\n\nPehla Somvar kab se?"
    svc = _service([ScriptedProvider("gemini", reply)], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: "v_stay:step"
    try:
        out = "".join([d async for d in svc.generate_stream(
            "ok", [], history, "hi",
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="v20")])
    finally:
        chat_flow.decide_v20_stage = orig
    assert "kuch kha lo" in out


@pytest.mark.asyncio
async def test_the_practice_reply_itself_is_never_filtered():
    reply = "सोलह सोमवार का व्रत रखो। शाम को फल और दूध लो, आराम से पूजा करो।"
    svc = _service([ScriptedProvider("gemini", reply)], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: chat_flow.PRACTICE
    try:
        out = "".join([d async for d in svc.generate_stream(
            "हाँ बताओ", [], _AFTER_VERSE, "hi",
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="v20")])
    finally:
        chat_flow.decide_v20_stage = orig
    assert "आराम से पूजा" in out and "फल और दूध" in out


# Aryaman 2026-10-09 (Mahadev, Hinglish): the practice came out as Shiv's English
# Practice Map line pasted word for word. The practice turn ends on a language note.
_MAHADEV_HINGLISH = [
    {"role": "user", "content": "Thak gya hu"},
    {"role": "assistant", "content": "Mujhe batao, kis baat ne tumhe itna thaka diya hai?"},
    {"role": "user", "content": "Roj ki bhag dod ne"},
    {"role": "assistant", "content": "Kya business aur ghar ke beech chain nahi mil pa raha?"},
    {"role": "user", "content": "Main job karta hu"},
]
_HINDI = [{"role": "user", "content": "मैं रोज़ की भाग दौड़ से थक गया हूँ"},
          {"role": "assistant", "content": "किस बात ने तुम्हें इतना थका दिया?"},
          {"role": "user", "content": "मैं नौकरी करता हूँ"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("lang,query,history,expect", [
    ("hi-en", "Haa", _MAHADEV_HINGLISH, "own Hinglish words"),
    ("hi", "हाँ", _HINDI, "own Hindi"),
    ("en", "yes, please tell me", _AFTER_VERSE, "plain English words")])
async def test_practice_turn_ends_on_its_language(lang, query, history, expect):
    from tests.test_llm_router import FakeProvider
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: chat_flow.PRACTICE
    try:
        _ = [d async for d in svc.generate_stream(
            query, [], history, lang,
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="v20")]
    finally:
        chat_flow.decide_v20_stage = orig
    turn = gemini.last_messages[-1]["content"]
    assert expect in turn
    assert turn.rstrip().endswith("]") and "LANGUAGE OF THE PRACTICE" in turn[-600:]


@pytest.mark.asyncio
async def test_other_turns_get_no_practice_language_note():
    from tests.test_llm_router import FakeProvider
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: "v_talk:step"
    try:
        _ = [d async for d in svc.generate_stream(
            "kuch nahi kiya", [], _AFTER_VERSE, "hi-en",
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="v20")]
    finally:
        chat_flow.decide_v20_stage = orig
    assert "LANGUAGE OF THE PRACTICE" not in gemini.last_messages[-1]["content"]


def test_no_god_is_told_to_copy_the_map_wording():
    # Aryaman 2026-10-09 "fix for all gods": every Practice Map header said "Copy the
    # wording", which beat the language rule and pasted English rows into Hinglish chats.
    from app.services import prompt_deities as pd
    for gid in ("krishna", "shiva", "ambe_maa", "kali", "khatoo_shyam", "sai_baba"):
        src = pd._resolve_persona(gid)[0].practice_source if hasattr(pd, "_resolve_persona") \
            else llm._resolve_persona(gid)[0].practice_source
        assert "Copy the wording" not in src, gid
        assert "never paste a row written in another language" in src, gid


# V21 = V20 + the contradiction fixes Aryaman approved 2026-10-09 (C4, C9, C11 in
# code). V20 itself must stay exactly as it was.
_PRESENCE_HIST = [
    {"role": "user", "content": "Thak gya hu"},
    {"role": "assistant", "content": "Main yahin hoon. Kis baat ne thaka diya?", "stage": "v_ask:invite"},
    {"role": "user", "content": "Roj ki bhag dod ne, main job karta hu"},
]


async def _v20_turn(stage, query, history, profile):
    from tests.test_llm_router import FakeProvider
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: stage
    try:
        _ = [d async for d in svc.generate_stream(
            query, [], history, "hi", system_prompt_override="SYS",
            augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id=profile)]
    finally:
        chat_flow.decide_v20_stage = orig
    return gemini


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,stage,banned", [
    ("v21", chat_flow.PRACTICE, False), ("v21", chat_flow.C_VERSE, False), ("v21", "v_talk:step", True),
    ("v20", chat_flow.PRACTICE, True), ("v20", chat_flow.C_VERSE, True)])
async def test_c9_v21_god_says_he_is_with_them_on_verse_and_practice(profile, stage, banned):
    gemini = await _v20_turn(stage, "haan batao upay", _PRESENCE_HIST, profile)
    assert ("'I am with you' type line" in gemini.last_messages[-1]["content"]) is banned


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,fixed", [("v21", True), ("v20", False)])
async def test_c11_v21_hinglish_keeps_the_verse_devanagari(profile, fixed):
    gemini = await _v20_turn("v_talk:step", "kuch nahi kiya abhi tak", _PRESENCE_HIST, profile)
    assert ("no Devanagari anywhere" not in gemini.last_system) is fixed
    assert ("except the Sanskrit lines of a verse" in gemini.last_system) is fixed


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,fixed", [("v21", True), ("v20", False)])
async def test_c4_v21_no_verse_after_the_practice(profile, fixed):
    gemini = await _v20_turn("v_stay:step", "kal mera exam hai, taiyari nahi hui", _PRESENCE_HIST, profile)
    assert ("No new verse.]" in gemini.last_messages[-1]["content"]) is fixed


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,fixed", [("v21", True), ("v20", False)])
async def test_c1_c10_v21_practice_ends_on_a_question(profile, fixed):
    gemini = await _v20_turn(chat_flow.PRACTICE, "haan batao upay", _PRESENCE_HIST, profile)
    note = gemini.last_messages[-1]["content"]
    assert ("no question. Three parts" not in note) is fixed           # C1
    assert ("is a STATEMENT ('I will be with you" not in note) is fixed
    assert ("then ONE short question about starting it" in note) is fixed
    assert ("Under ~70 words" not in note) is fixed                     # C10


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,fixed", [("v21", True), ("v20", False)])
async def test_c13_v21_no_practice_outside_the_practice_step(profile, fixed):
    gemini = await _v20_turn("v_talk:step", "kuch nahi kiya abhi tak", _PRESENCE_HIST, profile)
    assert ("may still give a practice" not in gemini.last_messages[-1]["content"]) is fixed
