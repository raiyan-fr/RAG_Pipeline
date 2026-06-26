"""Gemini (Vertex AI) chat provider.

Wraps the Vertex `GenerativeModel` streaming call that previously lived inline
in LLMService. Vertex has no reasoning-effort knob, so that hint is ignored.
"""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, AsyncGenerator

from app.services.providers.base import ChatProvider
from app.utils.logging import get_logger

if TYPE_CHECKING:
    from vertexai.generative_models import GenerativeModel

logger = get_logger(__name__)


class GeminiProvider(ChatProvider):
    """Streams from Gemini via Vertex AI."""

    name = "gemini"

    def __init__(self, model_name: str) -> None:
        self._model_name = model_name
        # Built lazily on first use: vertexai.init() must run at startup first,
        # and the system prompt is constant so one model instance is reused.
        self._model: GenerativeModel | None = None
        self._system_prompt: str | None = None
        logger.info("gemini_provider_initialized", model=model_name)

    def _get_model(self, system_prompt: str) -> GenerativeModel:
        from vertexai.generative_models import GenerativeModel  # noqa: PLC0415

        if self._model is None or self._system_prompt != system_prompt:
            self._model = GenerativeModel(
                model_name=self._model_name,
                system_instruction=system_prompt,
            )
            self._system_prompt = system_prompt
        return self._model

    @staticmethod
    def _to_contents(messages: list[dict[str, str]]) -> list[dict]:
        contents: list[dict] = []
        for msg in messages:
            role = "user" if msg["role"] == "user" else "model"
            contents.append({"role": role, "parts": [{"text": msg["content"]}]})
        return contents

    async def stream(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, str]],
        reasoning_effort: str = "low",
        model: str | None = None,
        cache: bool = False,
    ) -> AsyncGenerator[str, None]:
        # `model`/`cache` are part of the provider-neutral interface; Vertex serves
        # one fixed model and caches implicitly, so both are ignored here.
        model = self._get_model(system_prompt)
        contents = self._to_contents(messages)

        # Vertex's streaming generator is sync; run the kickoff off the loop.
        response = await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: model.generate_content(contents, stream=True),
        )
        for chunk in response:
            if chunk.text:
                yield chunk.text
