"""V20 clean (profile "v20c", test copy, 2026-10-09): the same flow as V20 with FIVE
merged notes per reply instead of 12–14, and none of the contradictions found by the
prompt health check (Prompts/V20 Personality/Prompt Health Check v1)."""
import pytest

from app.services import chat_flow
from tests.test_llm_router import FakeProvider, _service

_HIST = [{"role": "user", "content": "Thak gya hu"},
         {"role": "assistant", "content": "Kis baat ne thaka diya?", "stage": "v_ask:invite"},
         {"role": "user", "content": "Roj ki bhag dod ne, main job karta hu"}]
_AFTER = _HIST + [{"role": "assistant", "stage": chat_flow.C_VERSE, "content": (
    "Maine Shiv Puran mein kaha hai —\n> श्लोक\n> — Shiv Puran\n> \"Main tumhare saath hoon.\"\n"
    "Ab tum kya chahte ho?")}]


async def _turn(profile, stage, query, history, lang="hi"):
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: stage
    try:
        _ = [d async for d in svc.generate_stream(
            query, [], history, lang, system_prompt_override="SYS",
            augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id=profile)]
    finally:
        chat_flow.decide_v20_stage = orig
    return gemini.last_messages[-1]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,query,history", [
    ("v_ask:when", "kai dino se", _HIST),
    (chat_flow.C_VERSE, "haan yahi baat hai", _HIST),
    ("v_talk:step", "kuch nahi kiya abhi tak", _AFTER),
    (chat_flow.PRACTICE, "haan batao upay", _AFTER),
])
async def test_clean_sends_five_notes_and_v20_is_unchanged(stage, query, history):
    clean = await _turn("v20c", stage, query, history)
    live = await _turn("v20", stage, query, history)
    assert clean.split(query, 1)[1].count("\n\n[") == 5
    assert live.split(query, 1)[1].count("\n\n[") > 5          # live V20 untouched
    assert not clean.startswith("[RESPOND IN")                 # language said once, last
    assert "This overrides any 'no question' instruction" not in clean


@pytest.mark.asyncio
async def test_clean_practice_has_no_contradictions():
    note = await _turn("v20c", chat_flow.PRACTICE, "haan batao upay", _AFTER)
    assert "THE PRACTICE" in note and "question about when they will start" in note
    assert "no question" not in note.lower()                  # C1
    assert "Under ~70 words" not in note                      # C10
    assert "'I am here'" not in note                          # C9: the promise is wanted here
    assert "may still give a practice" not in note            # C13
    assert note.rstrip().endswith("Devanagari.]")             # language last


@pytest.mark.asyncio
async def test_clean_advice_is_confident_and_personal():
    note = await _turn("v20c", "v_talk:step", "kuch nahi kiya abhi tak", _AFTER)
    assert "with certainty" in note and "never 'maybe'" in note
    assert "THIS PERSON" in note and "Roj ki bhag dod ne" in note
    assert "Never body-care advice" in note
    assert "may still give a practice" not in note


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,devanagari_banned", [("v20c", False), ("v20", True)])
async def test_clean_hinglish_allows_the_verse_devanagari(profile, devanagari_banned):
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    _ = [d async for d in svc.generate_stream(
        "kuch nahi kiya abhi tak", [], _AFTER, "hi", system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id=profile)]
    assert ("no Devanagari anywhere" in gemini.last_system) is devanagari_banned
