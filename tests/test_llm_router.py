"""Unit tests for LLMService per-language provider routing + fallback.

Routing keys on the language DETECTED from the message (not the frontend param).
generate_stream is called with prompt overrides so it never touches Firestore.
"""
from __future__ import annotations

import pytest

from app.services.llm import LLMService
from app.services.providers.base import ChatProvider


class FakeProvider(ChatProvider):
    def __init__(self, name: str, *, words: int = 3, fail: bool = False) -> None:
        self.name = name
        self._words = words
        self._fail = fail
        self.calls = 0

    async def stream(self, *, system_prompt, messages, reasoning_effort="low"):
        self.calls += 1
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
        suggestions_model_name="gemini-2.5-flash",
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


@pytest.mark.asyncio
async def test_word_cap_truncates_long_output():
    big = FakeProvider("gemini", words=600)
    svc = _service([big])
    out = await _run(svc, "నాకు సహాయం కావాలి", language="te")  # → gemini
    assert len(out.split()) <= 300
