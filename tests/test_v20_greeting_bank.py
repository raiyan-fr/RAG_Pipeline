"""V20 greeting bank (Aryaman, 2026-10-08): each god's own 3–4 approved greetings,
picked by code, never the same twice in a row, with the user's name, no model call."""
import pytest

from app.services import greeting_bank as g


def test_every_live_god_has_three_or_four_greetings_in_three_languages():
    for god in ("krishna", "shiva", "ambe_maa", "kali", "khatoo_shyam", "sai_baba"):
        lines = g.GREETINGS[god]
        assert 3 <= len(lines) <= 4
        for line in lines:
            for lang in ("en", "hi-en", "hi"):
                text = line[lang]
                assert "{name}" in text and text.rstrip().endswith("?")
                assert "hello" not in text.lower().split() and not text.lower().startswith("hi ")


def test_never_the_same_greeting_twice_in_a_row():
    n = len(g.GREETINGS["krishna"])
    seen = [g.next_index("krishna", i) for i in range(n)]
    assert all(seen[i] != i for i in range(n))
    assert g.next_index("krishna", n - 1) == 0


def test_name_is_used_and_clean_without_it():
    assert "Rahul" in g.render("krishna", 0, "en", "Rahul")
    for god, lines in g.GREETINGS.items():
        for i in range(len(lines)):
            for lang in ("en", "hi-en", "hi"):
                t = g.render(god, i, lang)
                assert "{name}" not in t and ",," not in t and " ," not in t and ".," not in t
                assert not t.startswith((",", ".", "।"))


class _Fake:
    name = "gemini"
    calls = 0

    async def stream(self, **k):
        _Fake.calls += 1
        yield "model reply"


@pytest.mark.asyncio
async def test_bare_greeting_on_v20_uses_the_bank_without_a_model_call():
    from app.services.llm import LLMService

    class LC:
        def get_language_name(self, code):
            return "English"

    svc = LLMService(providers={"gemini": _Fake()}, language_config=LC(),
                     suggestions_model_slug="x", default_provider="gemini", glm_languages=())
    out = "".join([d async for d in svc.generate_stream(
        "radhe radhe", [], [], "en", god="krishna", devotee_name="Rahul",
        system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id="v20")])
    assert _Fake.calls == 0
    assert "Rahul" in out and out in {g.render("krishna", i, "en", "Rahul") for i in range(4)}
