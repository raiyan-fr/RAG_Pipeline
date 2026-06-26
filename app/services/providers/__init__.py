"""Streaming chat-completion providers (Gemini, OpenRouter/GLM, ...).

LLMService owns all prompt construction and routing; a provider's only job is
to take an already-built, provider-neutral prompt and stream raw text deltas.

OpenRouterProvider is the generic catalogue client (any model, per-request);
GLMProvider is the same client pinned to the "glm" routing id for per-language
routing.
"""
from app.services.providers.base import ChatProvider
from app.services.providers.gemini_provider import GeminiProvider
from app.services.providers.openrouter_provider import GLMProvider, OpenRouterProvider

__all__ = ["ChatProvider", "GeminiProvider", "GLMProvider", "OpenRouterProvider"]
