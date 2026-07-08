"""OpenRouter chat provider — one client, any model.

OpenRouter exposes an OpenAI-compatible Chat Completions API
(`https://openrouter.ai/api/v1`), so a single provider instance can stream from
*any* model on the catalogue (GLM, GPT, Claude, Gemini, DeepSeek, Qwen, ...) just
by changing the `model` slug passed to `stream()`. This is what lets the admin
panel switch the live chat model at runtime without a redeploy: the model is a
per-request argument, never baked into the instance.

Transport is raw httpx (already a dependency) streaming Server-Sent Events, so we
avoid pulling in the openai SDK. One AsyncClient is reused for connection pooling
under load.

Prompt caching
--------------
OpenRouter has no cache of its own — it forwards to the underlying provider's
cache. Some providers auto-cache (OpenAI, Gemini 2.5, DeepSeek, Grok, Groq,
Moonshot); Anthropic and Qwen require an explicit `cache_control` breakpoint per
content block. When ``cache=True`` we wrap the system prompt — the largest stable
prefix in the RAG flow — in a structured content block carrying
``cache_control: {"type": "ephemeral"}``. For auto-cache providers this is a
harmless no-op; for Anthropic/Qwen it activates the discount. Retrieved scripture
chunks live in the *user* turn (after the breakpoint) and are never cached, since
they change every query.
"""
from __future__ import annotations

import json
from typing import Any, AsyncGenerator

import httpx

from app.services.providers.base import ChatProvider
from app.utils.logging import get_logger

logger = get_logger(__name__)


class OpenRouterProvider(ChatProvider):
    """Streams from any OpenRouter model via the OpenAI-compatible endpoint."""

    name = "openrouter"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://openrouter.ai/api/v1",
        model: str = "",
        referer: str = "",
        title: str = "",
        timeout: float = 60.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        # Default model — used only when a call doesn't pass an explicit `model`
        # (e.g. the per-language "glm" route). The admin override always passes one.
        self._model = model
        self.default_model = model or None
        self._referer = referer
        self._title = title
        # Reused across requests — do NOT create a client per call under load.
        self._client = httpx.AsyncClient(timeout=timeout)
        logger.info(
            "openrouter_provider_initialized", default_model=model, base_url=self._base_url
        )

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        # OpenRouter attribution (ignored by direct providers).
        if self._referer:
            headers["HTTP-Referer"] = self._referer
        if self._title:
            headers["X-Title"] = self._title
        return headers

    @staticmethod
    def _system_message(system_prompt: str, cache: bool) -> dict[str, Any]:
        """Build the system turn, optionally with an ephemeral cache breakpoint.

        Anthropic/Qwen need the structured content-block form to cache; auto-cache
        providers ignore the extra field, so it is safe to always send when caching
        is requested.
        """
        if cache:
            return {
                "role": "system",
                "content": [
                    {
                        "type": "text",
                        "text": system_prompt,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
            }
        return {"role": "system", "content": system_prompt}

    async def stream(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, str]],
        reasoning_effort: str = "low",
        model: str | None = None,
        cache: bool = False,
    ) -> AsyncGenerator[str, None]:
        if not self._api_key:
            raise RuntimeError("OpenRouter provider is missing an API key")

        model_id = model or self._model
        if not model_id:
            raise RuntimeError("OpenRouter provider called without a model id")

        payload: dict[str, Any] = {
            "model": model_id,
            "stream": True,
            "messages": [self._system_message(system_prompt, cache), *messages],
            # Effort comes from the registry/config ("low" floor for a live chat
            # UX). Non-reasoning models ignore this field.
            "reasoning": {"effort": reasoning_effort},
            # Ask OpenRouter to append a usage block on the final SSE chunk so we
            # can log cache hits without a second request.
            "usage": {"include": True},
        }
        url = f"{self._base_url}/chat/completions"

        async with self._client.stream(
            "POST", url, headers=self._headers(), json=payload
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[len("data:"):].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                # Final chunk carries usage (with prompt_tokens_details.cached_tokens).
                usage = obj.get("usage")
                if usage:
                    self._log_usage(model_id, cache, usage)
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                content = delta.get("content")
                if content:
                    yield content

    async def complete(
        self,
        *,
        messages: list[dict[str, str]],
        model: str | None = None,
        timeout: float | None = None,
    ) -> str:
        """Non-streaming chat completion — for short, latency-sensitive calls

        (e.g. suggestion chips) where SSE parsing overhead isn't worth it.
        No system prompt: caller passes a self-contained user turn. Reasoning
        is left unset so non-reasoning/lite models don't pay a thinking tax.
        """
        if not self._api_key:
            raise RuntimeError("OpenRouter provider is missing an API key")

        model_id = model or self._model
        if not model_id:
            raise RuntimeError("OpenRouter provider called without a model id")

        payload: dict[str, Any] = {"model": model_id, "stream": False, "messages": messages}
        url = f"{self._base_url}/chat/completions"

        resp = await self._client.post(
            url, headers=self._headers(), json=payload,
            timeout=timeout if timeout is not None else self._client.timeout,
        )
        resp.raise_for_status()
        obj = resp.json()
        usage = obj.get("usage")
        if usage:
            self._log_usage(model_id, False, usage)
        choices = obj.get("choices") or []
        if not choices:
            return ""
        return (choices[0].get("message") or {}).get("content") or ""

    @staticmethod
    def _log_usage(model_id: str, cache: bool, usage: dict[str, Any]) -> None:
        details = usage.get("prompt_tokens_details") or {}
        logger.info(
            "openrouter_usage",
            model=model_id,
            cache_requested=cache,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            cached_tokens=details.get("cached_tokens"),
        )


class GLMProvider(OpenRouterProvider):
    """GLM 5.2 (z.ai) via OpenRouter — kept as a distinct id for per-language routing.

    Behaviourally identical to OpenRouterProvider; only the routing `name` differs
    so the language router can address it as "glm". The model slug is supplied at
    construction (its default) and used whenever `stream()` is called without an
    explicit model.
    """

    name = "glm"
