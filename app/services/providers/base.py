"""Provider-neutral streaming chat interface.

A ChatProvider receives a fully-built prompt (system text + ordered turns) and
yields response text deltas. It deliberately knows nothing about RAG context,
language instructions, greeting rules or the word cap — all of that lives in
LLMService so every provider behaves identically and is swappable per-language.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import AsyncGenerator


class ChatProvider(ABC):
    """A streaming chat-completion backend."""

    #: short, stable id used for routing + logging (e.g. "gemini", "glm").
    name: str = "base"

    #: model id served when a call passes model=None — exposed so LLMService can
    #: log the model that ACTUALLY answered (a fallback path uses this default,
    #: and logging the intended override there would lie).
    default_model: str | None = None

    @abstractmethod
    def stream(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, str]],
        reasoning_effort: str = "low",
        model: str | None = None,
        cache: bool = False,
    ) -> AsyncGenerator[str, None]:
        """Stream response text deltas for the given conversation.

        Args:
            system_prompt: persona / behaviour instructions.
            messages: ordered turns ``[{"role": "user"|"assistant",
                "content": str}, ...]`` ending with the current user turn.
            reasoning_effort: hint for reasoning models ("low" keeps chat
                snappy); providers without a reasoning knob ignore it.
            model: catalogue model id to use for this turn. Providers that serve
                a single fixed model (e.g. Gemini/Vertex) ignore it; the
                OpenRouter provider uses it to pick the live model.
            cache: when True, request prompt caching of the stable prefix (system
                prompt). Providers without caching ignore it.
        """
        raise NotImplementedError
