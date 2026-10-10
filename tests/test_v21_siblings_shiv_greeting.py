"""V21 (Aryaman 2026-10-10): a sibling's name is asked ("my sister is dying"); elders and
the rest of the family never. Shiv gets four new greetings. V20 unchanged."""
import pytest

from app.services import chat_flow, greeting_bank


@pytest.mark.parametrize("who", ["sister", "brother", "bhai", "behen", "बहन", "younger sister"])
def test_v21_asks_a_siblings_name(who):
    card = {"what": "accident", "who": who, "when": ""}
    assert chat_flow.v20_name_question(card, v21=True) == "name"
    assert chat_flow.v20_name_question(card) is None                 # V20 unchanged


@pytest.mark.parametrize("who", ["mother", "father", "dadi", "son", "wife", "cousin", "didi", "bhaiya"])
def test_v21_still_never_asks_the_rest_of_the_family(who):
    assert chat_flow.v20_name_question({"what": "x", "who": who, "when": ""}, v21=True) is None


def test_v21_sibling_already_named():
    assert chat_flow.v20_name_question({"what": "x", "who": "sister Priya", "when": ""}, v21=True) is None


@pytest.mark.parametrize("lang", ["en", "hi-en", "hi"])
def test_v21_shiv_greetings(lang):
    for i in range(4):
        new = greeting_bank.render("shiva", i, lang, "Asha", v21=True)
        assert "Asha" in new and new.rstrip().endswith(("?", "？"))
        assert new == greeting_bank.V21_GREETINGS["shiva"][i][lang].replace("{name}", "Asha")
    old = [greeting_bank.render("shiva", i, lang, "Asha") for i in range(4)]
    assert any("Nothing you bring" in o or "नहीं हिलूँगा" in o or "nahi hilunga" in o for o in old)


def test_v21_shiv_greetings_fit_any_user():
    for line in greeting_bank.V21_GREETINGS["shiva"]:
        assert "aaye ho" not in line["hi-en"] and "laaye" not in line["hi-en"]
        assert "आए हो" not in line["hi"]
        assert not line["en"].startswith(("Hi", "Hello"))


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,fixed", [("v21", True), ("v20", False)])
async def test_name_step_has_no_choice_of_two(profile, fixed):
    from app.services import llm
    from tests.test_llm_router import FakeProvider, _service
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    card = {"what": "accident", "who": "sister", "when": "yesterday", "summary": "x"}
    orig_stage, orig_plan = chat_flow.decide_v20_stage, llm.LLMService.plan_v20_turn

    async def plan(*a, **k):
        return {"card": card}
    chat_flow.decide_v20_stage = lambda *a, **k: "v_ask:name"
    llm.LLMService.plan_v20_turn = plan
    try:
        _ = [d async for d in svc.generate_stream(
            "suddenly, accident, yesterday", [], [{"role": "user", "content": "my sister is dying"},
                                                  {"role": "assistant", "content": "What happened?"}],
            "en", system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id=profile, god="shiva")]
    finally:
        chat_flow.decide_v20_stage, llm.LLMService.plan_v20_turn = orig_stage, orig_plan
    turn = gemini.last_messages[-1]["content"]
    assert "ask ONLY the name of the sister" in turn
    assert ("choice of two" not in turn) is fixed


def test_other_gods_same_greeting_in_v21():
    assert greeting_bank.render("krishna", 0, "en", "Asha", v21=True) == \
        greeting_bank.render("krishna", 0, "en", "Asha")
