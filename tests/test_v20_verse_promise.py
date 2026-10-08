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
