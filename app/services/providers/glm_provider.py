"""GLM 5.2 (z.ai) chat provider via OpenRouter's OpenAI-compatible API.

Uses raw httpx (already a dependency) to stream Server-Sent Events, so we avoid
pulling in the openai SDK. One AsyncClient is reused for connection pooling
under load. To swap to z.ai-direct in production later, only base_url + model id
change — this class stays the same.
"""
from __future__ import annotations

import json
from typing import AsyncGenerator

import httpx

from app.services.providers.base import ChatProvider
from app.utils.logging import get_logger

logger = get_logger(__name__)


class GLMProvider(ChatProvider):
    """Streams from GLM via an OpenAI-compatible Chat Completions endpoint."""

    name = "glm"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        referer: str = "",
        title: str = "",
        timeout: float = 60.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._referer = referer
        self._title = title
        # Reused across requests — do NOT create a client per call under load.
        self._client = httpx.AsyncClient(timeout=timeout)
        logger.info("glm_provider_initialized", model=model, base_url=self._base_url)

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        # OpenRouter attribution (ignored by z.ai-direct).
        if self._referer:
            headers["HTTP-Referer"] = self._referer
        if self._title:
            headers["X-Title"] = self._title
        return headers

    async def stream(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, str]],
        reasoning_effort: str = "low",
    ) -> AsyncGenerator[str, None]:
        if not self._api_key:
            raise RuntimeError("GLM provider is missing an API key")

        payload = {
            "model": self._model,
            "stream": True,
            "messages": [{"role": "system", "content": system_prompt}, *messages],
            # Keep replies fast: minimal reasoning for a live chat UX.
            "reasoning": {"effort": reasoning_effort},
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
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                content = delta.get("content")
                if content:
                    yield content
