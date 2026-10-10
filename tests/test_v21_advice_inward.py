"""V21 (Aryaman 2026-10-09): advice points the user inward, never at another person.
Shiv told a breakup chat "Ankit ko call ya message mat karo" because the step notes said
"what to say, to whom". V20 must stay exactly as it was."""
import pytest

from app.services import chat_flow, llm
from tests.test_v20_verse_promise import _AFTER_VERSE, _PRESENCE_HIST, _v20_turn


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["v_talk:step", "v_stay:step", "v_notalk:step", "v_wait:step"])
@pytest.mark.parametrize("profile,fixed", [("v21", True), ("v20", False)])
async def test_advice_rules_on_every_reply_after_the_verse(stage, profile, fixed):
    gemini = await _v20_turn(stage, "mujhe nhi pata main kya karu", _AFTER_VERSE, profile)
    turn = gemini.last_messages[-1]["content"]
    assert ("ADVICE — HARD RULES" in turn) is fixed
    old = llm._V20_STAY["step"] if stage.startswith("v_stay") else llm._V20_TALK["step"]
    assert (old in turn) is not fixed                    # V20 keeps its own step line
    assert ("small inward step" in turn) is fixed


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [chat_flow.C_VERSE, chat_flow.PRACTICE, "v_ask:what"])
async def test_no_advice_rules_on_verse_practice_or_before_the_verse(stage):
    history = _PRESENCE_HIST if stage == "v_ask:what" else _AFTER_VERSE
    gemini = await _v20_turn(stage, "haan batao", history, "v21")
    assert "ADVICE — HARD RULES" not in gemini.last_messages[-1]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [chat_flow.PRACTICE, "v_plan:when", "v_talk:step", "v_stay:step"])
@pytest.mark.parametrize("profile,fixed", [("v21", True), ("v20", False)])
async def test_never_sent_to_a_priest_or_temple(stage, profile, fixed):
    # Aryaman 2026-10-10: "Speak to a local priest or temple today" after a Rudrabhishek.
    gemini = await _v20_turn(stage, "yes", _AFTER_VERSE, profile)
    assert ("Never send the user to a priest" in gemini.last_messages[-1]["content"]) is fixed


def test_rules_are_flat_no_self_check():
    rules = llm._V21_ADVICE_RULES
    for grey in ("self-check", "Self-check", "would a", "if it fits", "when it fits", "coach"):
        assert grey not in rules
    assert "toward another person" in rules and "looking inward" in rules


def test_steps_swapped_inward():
    for old, new in llm._V21_STEP_SWAPS:
        assert "inward" in new and "to whom" not in new
        assert old in (llm._V20_TALK["step"], llm._V20_STAY["step"])
    assert "toward another person" in llm._V21_PRACTICAL_STEP_NOTE
    assert "what to say, to whom" in llm._V20_TALK["step"]      # V20 untouched
