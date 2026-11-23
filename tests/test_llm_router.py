"""Unit tests for LLMService per-language provider routing + fallback.

Routing keys on the language DETECTED from the message (not the frontend param).
generate_stream is called with prompt overrides so it never touches Firestore.
"""
from __future__ import annotations

import pytest

from app.services.llm import LLMService
from app.services.prompt_deities import DEITY_PERSONAS
from app.services.providers.base import ChatProvider


class FakeProvider(ChatProvider):
    def __init__(self, name: str, *, words: int = 3, fail: bool = False) -> None:
        self.name = name
        self._words = words
        self._fail = fail
        self.calls = 0
        self.last_model = None
        self.last_cache = None

    async def stream(
        self, *, system_prompt, messages, reasoning_effort="low", model=None, cache=False,
    ):
        self.calls += 1
        self.last_model = model
        self.last_cache = cache
        self.last_messages = messages
        self.last_system = system_prompt
        if self._fail:
            raise RuntimeError("boom")
        for i in range(self._words):
            yield f"{self.name}{i} "


class FakeLangConfig:
    def get_language_name(self, code: str) -> str:
        return {"hi": "Hindi", "en": "English", "te": "Telugu"}.get(code, "English")


def _service(providers, glm_languages=("hi", "hinglish", "en"), default="gemini"):
    return LLMService(
        providers={p.name: p for p in providers},
        language_config=FakeLangConfig(),
        suggestions_model_slug="google/gemini-2.5-flash-lite",
        default_provider=default,
        glm_languages=glm_languages,
    )


async def _run(svc, query, language="en"):
    out = []
    async for delta in svc.generate_stream(
        query, [], [], language,
        system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}",
    ):
        out.append(delta)
    return "".join(out)


@pytest.mark.asyncio
async def test_hindi_devanagari_routes_to_glm():
    gemini, glm = FakeProvider("gemini"), FakeProvider("glm")
    svc = _service([gemini, glm])
    out = await _run(svc, "मुझे शांति चाहिए")
    assert glm.calls == 1 and gemini.calls == 0
    assert "glm" in out


@pytest.mark.asyncio
async def test_english_routes_to_glm():
    gemini, glm = FakeProvider("gemini"), FakeProvider("glm")
    svc = _service([gemini, glm])
    await _run(svc, "I feel very lost and alone today")
    assert glm.calls == 1 and gemini.calls == 0


@pytest.mark.asyncio
async def test_telugu_routes_to_gemini():
    gemini, glm = FakeProvider("gemini"), FakeProvider("glm")
    svc = _service([gemini, glm])
    await _run(svc, "నాకు మనశ్శాంతి కావాలి", language="te")
    assert gemini.calls == 1 and glm.calls == 0


@pytest.mark.asyncio
async def test_glm_unregistered_falls_back_to_default():
    gemini = FakeProvider("gemini")  # glm not registered at all
    svc = _service([gemini])
    await _run(svc, "मुझे शांति चाहिए")  # would route to glm, but it's absent
    assert gemini.calls == 1


@pytest.mark.asyncio
async def test_glm_error_falls_back_to_gemini():
    gemini = FakeProvider("gemini")
    glm = FakeProvider("glm", fail=True)
    svc = _service([gemini, glm])
    out = await _run(svc, "मुझे शांति चाहिए")
    assert glm.calls == 1 and gemini.calls == 1  # tried glm, fell back
    assert "gemini" in out


class _QuotaError(Exception):
    """Shape of google.genai's APIError on a Vertex quota hit."""
    code = 429
    status = "RESOURCE_EXHAUSTED"


class _QuotaProvider(FakeProvider):
    async def stream(self, **kwargs):
        self.calls += 1
        raise _QuotaError("429 RESOURCE_EXHAUSTED")
        yield  # pragma: no cover — makes this an async generator


@pytest.mark.asyncio
async def test_fallback_log_carries_google_error_code_and_wait(monkeypatch):
    # RG-H112: the fallback log must say WHY the primary failed (429 quota vs
    # 404 region vs 5xx) and how long the user waited before the switch.
    # A recording logger, not structlog's capture_logs: structlog caches loggers
    # on first use, so capture_logs misses them once another test has logged.
    import app.services.llm as llm_module

    logs: list[dict] = []

    class _Recorder:
        def __getattr__(self, _level):
            return lambda event, **kw: logs.append({"event": event, **kw})

    monkeypatch.setattr(llm_module, "logger", _Recorder())
    gemini = FakeProvider("gemini")
    svc = _service([gemini, _QuotaProvider("glm")])
    await _run(svc, "मुझे शांति चाहिए")
    fb = next(e for e in logs if e["event"] == "llm_provider_fallback")
    assert fb["error_code"] == 429 and fb["error_status"] == "RESOURCE_EXHAUSTED"
    assert fb["error_type"] == "_QuotaError" and fb["failed_after_ms"] >= 0


@pytest.mark.asyncio
async def test_word_cap_truncates_long_output():
    big = FakeProvider("gemini", words=600)
    svc = _service([big])
    out = await _run(svc, "నాకు సహాయం కావాలి", language="te")  # → gemini
    assert len(out.split()) <= 300


# ── admin model override ──────────────────────────────────────────────────────

def _service_with_override(providers, override):
    async def resolver():
        return override
    return LLMService(
        providers={p.name: p for p in providers},
        language_config=FakeLangConfig(),
        suggestions_model_slug="google/gemini-2.5-flash-lite",
        default_provider="gemini",
        glm_languages=("hi", "hinglish", "en"),
        model_override_resolver=resolver,
    )


@pytest.mark.asyncio
async def test_override_forces_openrouter_for_all_languages():
    gemini, glm = FakeProvider("gemini"), FakeProvider("glm")
    openrouter = FakeProvider("openrouter")
    override = {"id": "gpt", "slug": "openai/gpt-4o", "supports_cache": True, "reasoning": "low"}
    svc = _service_with_override([gemini, glm, openrouter], override)
    # Telugu would normally route to gemini; override sends it to openrouter.
    await _run(svc, "నాకు మనశ్శాంతి కావాలి", language="te")
    assert openrouter.calls == 1 and gemini.calls == 0 and glm.calls == 0
    assert openrouter.last_model == "openai/gpt-4o"
    assert openrouter.last_cache is True


@pytest.mark.asyncio
async def test_override_none_keeps_per_language_routing():
    gemini, glm = FakeProvider("gemini"), FakeProvider("glm")
    openrouter = FakeProvider("openrouter")
    svc = _service_with_override([gemini, glm, openrouter], None)
    await _run(svc, "నాకు మనశ్శాంతి కావాలి", language="te")  # → gemini, no override
    assert gemini.calls == 1 and openrouter.calls == 0
    assert gemini.last_model is None


async def _run_kw(svc, query, language="en", **kw):
    out = []
    async for delta in svc.generate_stream(
        query, [], [], language,
        system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}",
        **kw,
    ):
        out.append(delta)
    return "".join(out)


@pytest.mark.asyncio
async def test_test_override_takes_precedence_over_production():
    gemini, glm = FakeProvider("gemini"), FakeProvider("glm")
    openrouter = FakeProvider("openrouter")
    prod = {"id": "prod", "slug": "prod/model", "supports_cache": False, "reasoning": "low"}
    svc = _service_with_override([gemini, glm, openrouter], prod)  # production = prod/model
    test = {"id": "test", "slug": "test/model", "supports_cache": True, "reasoning": "low"}
    await _run_kw(svc, "I feel lost", chat_model_override=test, apply_production_model=False)
    # The per-call test model wins; production model is never consulted.
    assert openrouter.calls == 1 and openrouter.last_model == "test/model"
    assert openrouter.last_cache is True
    assert gemini.calls == 0 and glm.calls == 0


@pytest.mark.asyncio
async def test_test_path_ignores_production_when_no_test_model():
    gemini, glm = FakeProvider("gemini"), FakeProvider("glm")
    openrouter = FakeProvider("openrouter")
    prod = {"id": "prod", "slug": "prod/model", "supports_cache": False, "reasoning": "low"}
    svc = _service_with_override([gemini, glm, openrouter], prod)
    # apply_production_model=False with no test model → plain per-language routing.
    await _run_kw(svc, "నాకు మనశ్శాంతి కావాలి", language="te", apply_production_model=False)
    assert gemini.calls == 1 and openrouter.calls == 0


@pytest.mark.asyncio
async def test_vertex_override_routes_to_gemini_with_stripped_slug():
    # A registry model marked provider="vertex" runs natively on the Gemini
    # provider, and the "google/" gateway prefix is stripped to a bare Vertex id.
    gemini, glm = FakeProvider("gemini"), FakeProvider("glm")
    openrouter = FakeProvider("openrouter")
    override = {
        "id": "flash3", "slug": "google/gemini-flash-3-preview",
        "provider": "vertex", "supports_cache": False, "reasoning": "low",
    }
    svc = _service_with_override([gemini, glm, openrouter], override)
    # English would normally route to glm; the vertex override sends it to gemini.
    await _run(svc, "I feel lost")
    assert gemini.calls == 1 and openrouter.calls == 0 and glm.calls == 0
    assert gemini.last_model == "gemini-flash-3-preview"


@pytest.mark.asyncio
async def test_vertex_override_falls_back_to_openrouter_when_gemini_absent():
    # Vertex provider missing → the override still runs, on OpenRouter, using the
    # original (unstripped) slug as a safety net.
    glm = FakeProvider("glm")
    openrouter = FakeProvider("openrouter")
    override = {
        "id": "flash3", "slug": "google/gemini-flash-3-preview",
        "provider": "vertex", "supports_cache": False, "reasoning": "low",
    }
    svc = _service_with_override([glm, openrouter], override)
    await _run(svc, "I feel lost")
    assert openrouter.calls == 1 and glm.calls == 0
    assert openrouter.last_model == "google/gemini-flash-3-preview"


@pytest.mark.asyncio
async def test_openrouter_override_unaffected_by_provider_default():
    # No provider key (or provider="openrouter") keeps the OpenRouter path.
    gemini, glm = FakeProvider("gemini"), FakeProvider("glm")
    openrouter = FakeProvider("openrouter")
    override = {"id": "gpt", "slug": "openai/gpt-4o", "provider": "openrouter",
                "supports_cache": True, "reasoning": "low"}
    svc = _service_with_override([gemini, glm, openrouter], override)
    await _run(svc, "I feel lost")
    assert openrouter.calls == 1 and gemini.calls == 0
    assert openrouter.last_model == "openai/gpt-4o"


@pytest.mark.asyncio
async def test_override_ignored_when_openrouter_absent():
    # Override set but no openrouter provider registered → fail safe to language routing.
    gemini, glm = FakeProvider("gemini"), FakeProvider("glm")
    override = {"id": "gpt", "slug": "openai/gpt-4o", "supports_cache": True, "reasoning": "low"}
    svc = _service_with_override([gemini, glm], override)
    await _run(svc, "నాకు మనశ్శాంతి కావాలి", language="te")  # → gemini fallback
    assert gemini.calls == 1


# ── suggestions provider routing ──────────────────────────────────────────────

class FakeCompleteProvider(FakeProvider):
    """FakeProvider that also answers complete() — for the suggestions path."""
    def __init__(self, name):
        super().__init__(name)
        self.complete_calls = 0
        self.complete_model = None

    async def complete(self, *, messages, model=None, timeout=None):
        self.complete_calls += 1
        self.complete_model = model
        return '["Q1?", "Q2?"]'


def _suggestions_service(providers, *, suggestions_provider, suggestions_model):
    return LLMService(
        providers={p.name: p for p in providers},
        language_config=FakeLangConfig(),
        suggestions_model_slug=suggestions_model,
        default_provider="gemini",
        glm_languages=("hi", "hinglish", "en"),
        suggestions_provider=suggestions_provider,
    )


@pytest.mark.asyncio
async def test_suggestions_route_to_vertex():
    gemini = FakeCompleteProvider("gemini")
    openrouter = FakeCompleteProvider("openrouter")
    svc = _suggestions_service(
        [gemini, openrouter],
        suggestions_provider="vertex", suggestions_model="gemini-2.5-flash-lite",
    )
    out = await svc.generate_suggestions("kya karu", "some answer", "en")
    assert gemini.complete_calls == 1 and openrouter.complete_calls == 0
    assert gemini.complete_model == "gemini-2.5-flash-lite"
    assert out == ["Q1?", "Q2?"]


@pytest.mark.asyncio
async def test_suggestions_default_to_openrouter():
    gemini = FakeCompleteProvider("gemini")
    openrouter = FakeCompleteProvider("openrouter")
    svc = _suggestions_service(
        [gemini, openrouter],
        suggestions_provider="openrouter", suggestions_model="google/gemini-2.5-flash-lite",
    )
    await svc.generate_suggestions("kya karu", "some answer", "en")
    assert openrouter.complete_calls == 1 and gemini.complete_calls == 0
    assert openrouter.complete_model == "google/gemini-2.5-flash-lite"


@pytest.mark.asyncio
async def test_aux_model_panel_pick_then_config_fallback():
    gemini, openrouter = FakeProvider("gemini"), FakeProvider("openrouter")
    picks = {"memory": {"slug": "google/gemini-3.1-flash-lite", "provider": "vertex"}}

    async def resolver(slot):
        if slot == "suggestions":
            raise RuntimeError("firestore down")
        return picks.get(slot)

    svc = LLMService(
        providers={"gemini": gemini, "openrouter": openrouter},
        language_config=FakeLangConfig(),
        suggestions_model_slug="gemini-2.5-flash-lite",
        suggestions_provider="vertex",
        aux_model_resolver=resolver,
    )
    # panel pick for memory → vertex, "google/" stripped
    assert await svc._aux_target("memory") == (gemini, "gemini-3.1-flash-lite")
    # resolver error → config default
    assert await svc._aux_target("suggestions") == (gemini, "gemini-2.5-flash-lite")
    # panel pick on openrouter keeps the full slug
    picks["memory"] = {"slug": "google/gemini-3.1-flash-lite", "provider": "openrouter"}
    assert await svc._aux_target("memory") == (openrouter, "google/gemini-3.1-flash-lite")


@pytest.mark.asyncio
@pytest.mark.parametrize("profile, appended", [("v15", True), ("v14", False)])
async def test_v15_reply_always_ends_on_a_question(profile, appended):
    gemini = FakeProvider("gemini", words=3)   # replies "gemini0 gemini1 gemini2 " — no "?"
    svc = _service([gemini], glm_languages=())
    out = []
    async for delta in svc.generate_stream(
        "my mother is sick and I am scared", [], [], "en",
        system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}",
        flow_profile_id=profile,
    ):
        out.append(delta)
    text = "".join(out)
    assert ("Tell me, what happened then?" in text) is appended
    assert ("END THIS REPLY WITH EXACTLY ONE QUESTION" in gemini.last_messages[-1]["content"]) is appended


def _assistant(text):
    return {"role": "assistant", "content": text}


async def _v16_turn(history, query="my exams went badly", words=3):
    gemini = FakeProvider("gemini", words=words)
    svc = _service([gemini], glm_languages=())
    out = []
    async for delta in svc.generate_stream(
        query, [], history, "en",
        system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}",
        flow_profile_id="v16",
    ):
        out.append(delta)
    return "".join(out), gemini.last_messages[-1]["content"]


@pytest.mark.asyncio
async def test_v16_asks_every_reply_and_caps_length():
    text, sent = await _v16_turn([{"role": "user", "content": "hi"}, _assistant("How are you?")])
    assert "END THIS REPLY WITH EXACTLY ONE QUESTION" in sent
    assert "Tell me, what happened then?" in text
    assert "Never under ~12 words.]" in sent
    assert sent.rstrip().endswith("[Reply in English.]")   # language note is the last word


def test_v16_prompt_drops_third_message_verse_push():
    from app.services.prompt_defaults import V16_GREETING_TEMPLATE, V16_SYSTEM_PROMPT
    assert "usually by their third message" not in V16_SYSTEM_PROMPT
    assert "OPEN WITH ONE WARM CONSOLING LINE" not in V16_SYSTEM_PROMPT
    assert "PLAIN, NOT POETIC" in V16_SYSTEM_PROMPT
    assert "at most 12 words" in V16_GREETING_TEMPLATE


@pytest.mark.asyncio
@pytest.mark.parametrize("profile, companion", [("v18", True), ("companion", False), ("v13", False), ("v16", False)])
async def test_krishna_companion_examples_only_on_companion(profile, companion):
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    async for _ in svc.generate_stream(
        "my wife and I barely talk anymore", [], [], "en", god="krishna",
        system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}",
        flow_profile_id=profile,
        stage_result=(res := {}),
        memory="PROBLEM: fights with wife", uid="u1",
    ):
        pass
    system = gemini.last_system
    assert res["memory"] is True and "fights with wife" in system   # memory on every profile
    assert ("the user will not say what is wrong" in system) is companion
    # [R-H47] a line only Krishna's (live) worked examples have
    marker = next(ln for ln in DEITY_PERSONAS["krishna"].examples.splitlines() if ln.startswith("EXAMPLE A"))
    assert (marker in system) is not companion


@pytest.mark.asyncio
async def test_v16_offer_line_and_hinglish_lock():
    hist = []
    for u in ["kuch theek nahi lag raha", "bahut kuch hai", "dost se ladai ho gayi", "usko bura lag gaya"]:
        hist += [{"role": "user", "content": u}, {"role": "assistant", "content": "Haan, main sun raha hoon.", "stage": "mood"}]
    hist.insert(0, {"role": "assistant", "content": "Kaise ho?", "stage": "mood"})
    text, sent = await _v16_turn(hist, query="main office mein uski baat kar raha tha")
    assert text.rstrip().endswith("Kya main iske liye ek puja ya mantra bataun?")
    assert "END THIS REPLY WITH EXACTLY ONE QUESTION" not in sent
    assert 'written exactly: "Kya main iske liye ek puja ya mantra bataun?"' in sent
    assert sent.rstrip().endswith("no English sentences.]")



@pytest.mark.asyncio
async def test_v17_every_reply_ends_on_a_question_practice_too():
    async def turn(query, history, profile="v17"):
        gemini = FakeProvider("gemini", words=3)
        svc = _service([gemini], glm_languages=())
        out = [d async for d in svc.generate_stream(
            query, [], history, "en",
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id=profile)]
        return "".join(out), gemini.last_messages[-1]["content"]
    asked = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "How are you?"}]
    for profile in ("v17", "companion"):
        text, sent = await turn("my exams went badly", asked, profile)
        assert "END THIS REPLY WITH EXACTLY ONE QUESTION" in sent    # even right after a question
        assert "This reply asks NONE" not in sent
        assert "Tell me, what happened then?" in text
    # The practice turn ("koi upay?") must not end the chat on a full stop.
    text, sent = await turn("koi upay batao", asked)
    assert "STAGE — PRACTICE" in sent and "END THIS REPLY WITH EXACTLY ONE QUESTION" in sent
    assert "Kya aaj se shuru kar sakte ho?" in text            # Hinglish chat, Hinglish ask


@pytest.mark.asyncio
async def test_v17_answers_how_are_you_instead_of_dodging():
    async def sent_for(query):
        gemini = FakeProvider("gemini", words=3)
        svc = _service([gemini], glm_languages=())
        _ = [d async for d in svc.generate_stream(
            query, [], [], "hi",
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="v17")]
        return gemini.last_messages[-1]["content"]
    for q in ("Kaise ho aap", "aap kaise hain prabhu?", "how are you", "आप कैसे हो"):
        assert "They asked how YOU are" in await sent_for(q), q
    for q in ("ye sab kaise ho gaya", "mera kaam kaise ho payega", "naukri chali gayi"):
        assert "They asked how YOU are" not in await sent_for(q), q



@pytest.mark.asyncio
async def test_v17_repetition_guards():
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    history = [{"role": "user", "content": "hi"},
               {"role": "assistant", "content": "Main yahin hoon.\nKya hua?"},
               {"role": "user", "content": "dost se ladai ho gayi"},
               {"role": "assistant", "content": "Yeh chubhta hai.\nKis baat par ladai hui?"}]
    _ = [d async for d in svc.generate_stream(
        "chhoti baat par", [], history, "hi",
        system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id="v17")]
    sent = gemini.last_messages[-1]["content"]
    assert "Do NOT use any 'I am here'" in sent
    assert "You already asked: Kya hua? | Kis baat par ladai hui?" in sent



@pytest.mark.asyncio
async def test_v17_practical_step_after_the_verse():
    async def sent_for(history):
        gemini = FakeProvider("gemini", words=3)
        svc = _service([gemini], glm_languages=())
        _ = [d async for d in svc.generate_stream(
            "haan woh baat hi nahi kar raha", [], history, "hi",
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="v17")]
        return gemini.last_messages[-1]["content"]
    before = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "Kya hua?", "stage": "mood"},
              {"role": "user", "content": "kuch nahi"}, {"role": "assistant", "content": "Batao.", "stage": "mood"}]
    note = "ONE clear real-world thing to do or say"
    assert note not in await sent_for(before)
    after = before + [{"role": "user", "content": "dost se ladai"},
                      {"role": "assistant", "content": "> shloka\n> — Gita\nYeh samjho.", "stage": "l_verse"}]
    assert note not in await sent_for(after)                 # right after the verse: not every reply
    later = after + [{"role": "user", "content": "hmm"}, {"role": "assistant", "content": "Haan.", "stage": "mood"}]
    assert note in await sent_for(later)                     # every other reply




def test_verse_turns_ask_for_devanagari_sanskrit_first():
    from app.services import chat_flow, llm
    for stage in (chat_flow.C_VERSE, chat_flow.L_VERSE):
        d = llm._COMPANION_DIRECTIVES.get(stage) or llm._STAGE_DIRECTIVES[stage]
        assert "ORIGINAL Sanskrit shloka in DEVANAGARI script" in d
        assert "TRANSLATION line is in the user's language" in d
        assert "NEVER compose, guess or translate into Sanskrit" in d


class ScriptedProvider(FakeProvider):
    """Streams a fixed reply, line by line — to test the output filters."""

    def __init__(self, name: str, text: str) -> None:
        super().__init__(name)
        self._text = text

    async def stream(self, *, system_prompt, messages, reasoning_effort="low", model=None, cache=False):
        self.last_messages = messages
        for line in self._text.split("\n"):
            yield line + "\n"


@pytest.mark.asyncio
async def test_system_adds_line_never_reaches_the_devotee():
    text = ("Main hoon na tumhare saath.\n\n"
            "[system adds: \"Would you like a practice to help with this?\"]\n\n"
            "Kya main iske liye ek puja ya mantra bataun?")
    svc = _service([ScriptedProvider("gemini", text)], glm_languages=())
    out = "".join([d async for d in svc.generate_stream(
        "haan din bhar", [], [], "hi",
        system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id="v18")])
    assert "[system adds" not in out
    assert "Main hoon na tumhare saath." in out and "puja ya mantra bataun" in out



@pytest.mark.asyncio
async def test_companion_turn_ends_with_the_chat_language():
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    history = [{"role": "user", "content": "kuch theek nahi lag raha yaar"},
               {"role": "assistant", "content": "Kya hua?", "stage": "c_find"}]
    _ = [d async for d in svc.generate_stream(
        "meri wife se roz ladai hoti hai", [], history, "hi",
        system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id="v18")]
    assert gemini.last_messages[-1]["content"].rstrip().endswith("no English sentences.]")



def test_companion_verse_step_guards_meaning():
    from app.services import chat_flow, llm
    assert "never one that seems to bless their anger" in llm._COMPANION_DIRECTIVES[chat_flow.C_VERSE]



@pytest.mark.asyncio
async def test_v17_first_hello_gets_the_greeting_cap():
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    _ = [d async for d in svc.generate_stream(
        "hello bagwan", [], [], "en",
        system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id="v17")]
    assert "at most 12 words" in gemini.last_messages[-1]["content"]



@pytest.mark.asyncio
async def test_v17_first_message_with_problem_is_heard_not_just_greeted():
    async def sent_for(query, memory=""):
        gemini = FakeProvider("gemini", words=3)
        svc = _service([gemini], glm_languages=())
        _ = [d async for d in svc.generate_stream(
            query, [], [], "hi", memory=memory,
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="v17")]
        return gemini.last_messages[-1]["content"]
    long_first = await sent_for("jis ladki se pyar karta hu vo kisi aur se shadi kar rhi")
    assert "THEY ALREADY TOLD YOU WHAT IS WRONG" in long_first and "at most 12 words" not in long_first
    assert "RETURNING DEVOTEE" in await sent_for("Radhe Radhe", memory="ONGOING: interview")


@pytest.mark.asyncio
async def test_v17_every_turn_forbids_invented_names():
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    history = [{"role": "user", "content": "naukri chali gayi"},
               {"role": "assistant", "content": "> shloka\n> — Gita\nKal kisi se baat karoge?", "stage": "l_verse"}]
    _ = [d async for d in svc.generate_stream(
        "ok", [], history, "hi",
        system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id="v17")]
    assert "Never invent people or names" in gemini.last_messages[-1]["content"]


@pytest.mark.asyncio
async def test_v17_no_verse_note_until_the_verse_moment():
    async def sent_for(query, history):
        gemini = FakeProvider("gemini", words=3)
        svc = _service([gemini], glm_languages=())
        _ = [d async for d in svc.generate_stream(
            query, [], history, "hi",
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="companion")]
        return gemini.last_messages[-1]["content"]
    early = [{"role": "user", "content": "Kaise ho aap"},
             {"role": "assistant", "content": "Main yahin hoon. Kya hua?", "stage": "mood"},
             {"role": "user", "content": "Main thoda preshan hu"},
             {"role": "assistant", "content": "Kis baat ne gher rakha hai?", "stage": "mood"}]
    assert "only know how they feel, no verse yet" in await sent_for("bahut kuch ho chuka hain", early)
    named = await sent_for("boss roz sabke saamne daant-ta hai", early)
    assert "They just told you what is wrong. NO VERSE yet" in named          # ask about it first
    landed = early + [{"role": "user", "content": "boss ne daanta"},
                      {"role": "assistant", "content": "> श्लोक\n> — Gita\n\"t\"\nKab se?", "stage": "l_verse"}]
    assert "only know how they feel, no verse yet" not in await sent_for("roz hota hai", landed)


@pytest.mark.asyncio
async def test_system_adds_as_last_line_never_reaches_the_devotee():
    # Live Preview 2026-10-08 (V20): the copied line was the reply's LAST line,
    # with no newline after it, so the line filter never saw it.
    text = ("Taking time on Sunday is a good choice.\n"
            "[system adds: \"Would you like a practice to help with this?\"]")
    class NoTrailingNewline(ScriptedProvider):
        async def stream(self, *, system_prompt, messages, reasoning_effort="low", model=None, cache=False):
            self.last_messages = messages
            for piece in (self._text[:45], self._text[45:70], self._text[70:]):
                yield piece

    svc = _service([NoTrailingNewline("gemini", text)], glm_languages=())
    out = "".join([d async for d in svc.generate_stream(
        "ok I can try that on sunday", [], [], "en",
        system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id="v20")])
    assert "[system adds" not in out
    assert "Taking time on Sunday" in out


@pytest.mark.asyncio
async def test_v20_runs_companion_turn_with_flow_note():
    # V20 = Companion (V17) + the drawn flow: the V17 per-turn notes (language,
    # length, no invented people) still apply, and the check gets "Is that right?".
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    history = [{"role": "user", "content": "hi"},
               {"role": "assistant", "content": "How are you feeling today?"},
               {"role": "user", "content": "my wife and I fight every day"},
               {"role": "assistant", "content": "Kya hua?", "stage": "v_ask:want"}]
    out = "".join([d async for d in svc.generate_stream(
        "I just want peace at home again", [], history, "en",
        system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id="v20")])
    turn = gemini.last_messages[-1]["content"]
    assert "Never add a person, place or detail" in turn   # V20's own-words note
    assert "LENGTH:" in turn
    assert "SAY THEIR PROBLEM BACK" in turn                 # helper failed → check (V18 rule)
    assert out.rstrip().endswith("Is that right?")


@pytest.mark.asyncio
async def test_v20_shows_no_reply_cards():
    svc = _service([FakeProvider("openrouter")], glm_languages=())
    hist = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "Come, sit with me."}]
    for stage in (None, "v_ask:what", "c_find_choices", "c_confirm", "c_talk_offer:0", "v_talk:step"):
        assert await svc.generate_suggestions("x", "reply", "en", history=hist,
                                              stage=stage, v20=True) == []


@pytest.mark.asyncio
async def test_v20_keeps_their_words_and_leans_into_the_god():
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    history = [{"role": "user", "content": "hi"},
               {"role": "assistant", "content": "Come, sit with me."}]
    _ = [d async for d in svc.generate_stream(
        "broke up with my girlfriend and now I feel alone", [], history, "en",
        system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id="v20", god="krishna")]
    turn = gemini.last_messages[-1]["content"]
    assert "If they said 'someone', say 'someone'" in turn
    assert "YOU ARE Krishna" in turn
    assert '"a friend"' not in turn
