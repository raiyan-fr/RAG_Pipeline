"""Gemini (Vertex AI) chat provider.

Runs on the google-genai client instead of the legacy vertexai SDK so the chat
path can use its OWN Vertex location, independent of the regional
vertexai.init() that embeddings/vector search need (asia-south1). Gemini 3
preview models are served only from the "global" endpoint — regional endpoints
404 them — so the chat location defaults to "global" (see config).

The registry `reasoning` value maps to Gemini 3's thinking_level; "low" is the
floor (disabling thinking entirely via "minimal" was removed — it hurt reply
quality). Gemini 2.5-era models reject thinking_level, so the config is only
attached for gemini-3* model ids.

Serves any Vertex Gemini model per-request: `stream()`/`complete()` take a
`model` id (None → the startup default). Models must exist at the configured
location or the call 404s — LLMService's provider fallback then covers it.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, AsyncGenerator, Optional

from app.services.providers.base import ChatProvider
from app.utils.logging import get_logger

if TYPE_CHECKING:
    from google import genai

logger = get_logger(__name__)

# Registry/env reasoning effort → Gemini 3 thinking_level. Unknown values —
# including stale "minimal" entries still in Firestore — fall back to "low"
# (cheap but not thought-free) rather than erroring a live turn.
_THINKING_LEVELS = {
    "low": "LOW",
    "medium": "MEDIUM",
    "high": "HIGH",
}


def _supports_thinking_level(model_name: str) -> bool:
    """Only Gemini 3.x accepts thinking_level; 2.5-era models reject it."""
    return model_name.startswith("gemini-3")


class GeminiProvider(ChatProvider):
    """Streams from Gemini via Vertex AI (google-genai client)."""

    name = "gemini"

    def __init__(self, model_name: str, *, project: str, location: str) -> None:
        self._default_model_name = model_name
        self.default_model = model_name
        self._project = project
        self._location = location
        # Built lazily: client creation reads ADC credentials, keep it off
        # import time. One client serves every model at this location.
        self._client: Optional["genai.Client"] = None
        logger.info(
            "gemini_provider_initialized",
            default_model=model_name, location=location,
        )

    def _get_client(self) -> "genai.Client":
        if self._client is None:
            from google import genai  # noqa: PLC0415

            self._client = genai.Client(
                vertexai=True, project=self._project, location=self._location,
            )
        return self._client

    def _build_config(
        self,
        model_name: str,
        system_prompt: str | None,
        reasoning_effort: str | None,
    ):
        from google.genai import types  # noqa: PLC0415

        thinking = None
        if reasoning_effort and _supports_thinking_level(model_name):
            level = _THINKING_LEVELS.get(reasoning_effort, "LOW")
            thinking = types.ThinkingConfig(thinking_level=level)
        return types.GenerateContentConfig(
            # Empty/None system prompt (e.g. the suggestions call) → None so
            # the API isn't handed a blank system_instruction.
            system_instruction=system_prompt or None,
            thinking_config=thinking,
        )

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
        # `cache` is ignored (Vertex caches implicitly). `model` selects the
        # Vertex Gemini model for this turn; None → the startup default.
        model_name = model or self._default_model_name
        client = self._get_client()
        response = await client.aio.models.generate_content_stream(
            model=model_name,
            contents=self._to_contents(messages),
            config=self._build_config(model_name, system_prompt, reasoning_effort),
        )
        usage = None
        async for chunk in response:
            # usage_metadata arrives on the final chunk; keep the last one seen.
            usage = getattr(chunk, "usage_metadata", None) or usage
            if chunk.text:
                yield chunk.text
        # Mirror of openrouter_usage — the per-call record of the model that
        # actually served and what it billed (thoughts_tokens = hidden reasoning,
        # the latency tax; may be 0/None when the model skips thinking on a
        # simple turn even at thinking_level LOW).
        logger.info(
            "vertex_usage",
            model=model_name,
            prompt_tokens=getattr(usage, "prompt_token_count", None),
            completion_tokens=getattr(usage, "candidates_token_count", None),
            thoughts_tokens=getattr(usage, "thoughts_token_count", None),
            # implicit-cache hits (billed 90% cheaper) — RG-M161
            cached_tokens=getattr(usage, "cached_content_token_count", None),
        )

    async def complete(
        self,
        *,
        messages: list[dict[str, str]],
        model: str | None = None,
        timeout: float | None = None,
    ) -> str:
        """Non-streaming completion — mirrors OpenRouterProvider.complete so the
        suggestion-chip path can run on Vertex too. No system prompt (the caller
        passes a self-contained user turn). Thinking is pinned to low on
        Gemini 3 models: chips are a tiny JSON call, deep reasoning is pure latency.
        `timeout` is advisory: the caller (generate_suggestions) wraps this in
        its own asyncio timeout.
        """
        model_name = model or self._default_model_name
        client = self._get_client()
        response = await client.aio.models.generate_content(
            model=model_name,
            contents=self._to_contents(messages),
            config=self._build_config(model_name, None, "low"),
        )
        usage = getattr(response, "usage_metadata", None)
        logger.info(
            "vertex_usage",
            model=model_name,
            prompt_tokens=getattr(usage, "prompt_token_count", None),
            completion_tokens=getattr(usage, "candidates_token_count", None),
            thoughts_tokens=getattr(usage, "thoughts_token_count", None),
            # implicit-cache hits (billed 90% cheaper) — RG-M161
            cached_tokens=getattr(usage, "cached_content_token_count", None),
        )
        return response.text or ""
