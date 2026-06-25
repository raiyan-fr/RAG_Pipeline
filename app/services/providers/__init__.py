"""Streaming chat-completion providers (Gemini, GLM, ...).

LLMService owns all prompt construction and routing; a provider's only job is
to take an already-built, provider-neutral prompt and stream raw text deltas.
"""
from app.services.providers.base import ChatProvider
from app.services.providers.gemini_provider import GeminiProvider
from app.services.providers.glm_provider import GLMProvider

__all__ = ["ChatProvider", "GeminiProvider", "GLMProvider"]
