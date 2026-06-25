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

    @abstractmethod
    def stream(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, str]],
        reasoning_effort: str = "low",
    ) -> AsyncGenerator[str, None]:
        """Stream response text deltas for the given conversation.

        Args:
            system_prompt: persona / behaviour instructions.
            messages: ordered turns ``[{"role": "user"|"assistant",
                "content": str}, ...]`` ending with the current user turn.
            reasoning_effort: hint for reasoning models ("low" keeps chat
                snappy); providers without a reasoning knob ignore it.
        """
        raise NotImplementedError
