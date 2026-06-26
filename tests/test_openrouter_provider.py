"""Unit tests for OpenRouterProvider request shaping (no network)."""
from __future__ import annotations

from app.services.providers.openrouter_provider import OpenRouterProvider


def test_system_message_plain_when_cache_off():
    msg = OpenRouterProvider._system_message("SYS PROMPT", cache=False)
    assert msg == {"role": "system", "content": "SYS PROMPT"}


def test_system_message_adds_cache_breakpoint_when_cache_on():
    msg = OpenRouterProvider._system_message("SYS PROMPT", cache=True)
    assert msg["role"] == "system"
    assert isinstance(msg["content"], list)
    block = msg["content"][0]
    assert block["type"] == "text"
    assert block["text"] == "SYS PROMPT"
    assert block["cache_control"] == {"type": "ephemeral"}


def test_glm_subclass_keeps_routing_name():
    from app.services.providers.openrouter_provider import GLMProvider

    p = GLMProvider(api_key="k", model="z-ai/glm-5.2")
    assert p.name == "glm"
    assert OpenRouterProvider(api_key="k", model="x").name == "openrouter"
