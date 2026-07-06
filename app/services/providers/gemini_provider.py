"""Gemini (Vertex AI) chat provider.

Wraps the Vertex `GenerativeModel` streaming call that previously lived inline
in LLMService. Vertex has no reasoning-effort knob, so that hint is ignored.

Serves any Vertex Gemini model per-request: `stream()`/`complete()` take a
`model` id (None → the startup default), so the admin panel can route a specific
Google model (e.g. a Flash preview) here for lower latency instead of OpenRouter.
Models must exist in the configured Vertex region or the call 404s — LLMService's
provider fallback then covers it.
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
        self._default_model_name = model_name
        # Built lazily on first use: vertexai.init() must run at startup first.
        # One GenerativeModel is cached per (model_name); it is rebuilt only when
        # the system prompt for that model changes. The provider now serves any
        # Vertex Gemini model per-request (the admin panel can route a specific
        # Google model here), not just the single startup default.
        self._cache: dict[str, tuple[GenerativeModel, str | None]] = {}
        logger.info("gemini_provider_initialized", default_model=model_name)

    def _get_model(self, model_name: str, system_prompt: str | None) -> GenerativeModel:
        from vertexai.generative_models import GenerativeModel  # noqa: PLC0415

        # Empty/None system prompt (e.g. the suggestions call) → pass None so
        # Vertex isn't handed a blank system_instruction.
        system_instruction = system_prompt or None
        cached = self._cache.get(model_name)
        if cached is None or cached[1] != system_instruction:
            model = GenerativeModel(
                model_name=model_name,
                system_instruction=system_instruction,
            )
            self._cache[model_name] = (model, system_instruction)
            return model
        return cached[0]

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
        # `cache` is ignored (Vertex caches implicitly). `model` selects the Vertex
        # Gemini model for this turn; None → the startup default. `reasoning_effort`
        # has no Vertex knob and is ignored.
        gen_model = self._get_model(model or self._default_model_name, system_prompt)
        contents = self._to_contents(messages)

        # Vertex's streaming generator is sync; run the kickoff off the loop.
        response = await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: gen_model.generate_content(contents, stream=True),
        )
        for chunk in response:
            if chunk.text:
                yield chunk.text

    async def complete(
        self,
        *,
        messages: list[dict[str, str]],
        model: str | None = None,
        timeout: float | None = None,
    ) -> str:
        """Non-streaming completion — mirrors OpenRouterProvider.complete so the
        suggestion-chip path can run on Vertex too. No system prompt (the caller
        passes a self-contained user turn). `timeout` is advisory: Vertex's SDK
        call is sync and runs in an executor, so the caller (generate_suggestions)
        wraps this in its own asyncio timeout rather than relying on it here.
        """
        gen_model = self._get_model(model or self._default_model_name, None)
        contents = self._to_contents(messages)
        response = await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: gen_model.generate_content(contents, stream=False),
        )
        return response.text or ""
