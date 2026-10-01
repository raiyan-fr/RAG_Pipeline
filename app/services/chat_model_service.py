# app/services/chat_model_service.py
#
# Runtime chat-model selection — controls WHICH LLM generates the reply.
#
# Two Firestore locations:
#   runtime_config/active_model   — the live chat selection (a model id, or "auto")
#   runtime_config/active_model_suggestions, active_model_memory — the same, for the
#                                   follow-up chips and the devotee-memory summariser
#                                   ("auto" there = the config default model)
#   chat_models/{id}              — the registry of OpenRouter models you can pick
#
# resolve_active_model(db) — the selector called by llm.py on each chat turn:
#   • "auto" (default)       → return None; llm.py keeps its per-language routing
#                              (Gemini for regional scripts, GLM for hi/hinglish/en)
#   • a specific model id    → return {slug, provider, supports_cache, reasoning};
#                              llm.py forces that model for ALL languages — via the
#                              OpenRouter gateway, or (provider="vertex") via Vertex
#                              AI native for lower latency on Google models. This is
#                              the A/B "test this model" override driven from the
#                              admin panel.
#
# A disabled/missing/unknown registry entry resolves back to "auto" so a bad
# selection can never take chat offline.
#
# The resolved selection is cached in-process for _CACHE_TTL_SECONDS to keep it
# off the chat hot path; set_active() / upsert_model() / delete_model() bust the
# cache so panel changes take effect within the TTL window at worst.

"""Runtime chat-model selection service (OpenRouter model toggle)."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Optional

from google.cloud.firestore_v1 import AsyncClient

from app.utils.logging import get_logger

logger = get_logger(__name__)


RUNTIME_COLLECTION = "runtime_config"
ACTIVE_DOC = "active_model"
# One live selection per use, all picking from the same chat_models registry.
SLOTS = {
    "chat": ACTIVE_DOC,
    "suggestions": "active_model_suggestions",
    "memory": "active_model_memory",
}
MODELS_COLLECTION = "chat_models"

AUTO = "auto"
# "low" is the floor for live chat — disabling thinking outright ("minimal")
# was tried on 2026-07-07 and measurably hurt reply quality, so it is no longer
# accepted; the levels trade latency for reasoning depth.
VALID_REASONING = ("low", "medium", "high")
# Where the model is actually served. "openrouter" (default) → the OpenRouter
# gateway with the stored slug; "vertex" → Vertex AI native (Gemini), which gives
# lower latency for Google models but only serves models available in the
# configured Vertex region. Slugs like "google/gemini-2.5-flash" are accepted for
# either — llm.py strips the "google/" prefix when handing a slug to Vertex.
VALID_PROVIDERS = ("openrouter", "vertex")

# Short TTL: the selection changes rarely (manual panel action) but is read on
# every chat turn, so cache the resolved value briefly instead of hitting
# Firestore each request.
_CACHE_TTL_SECONDS = 5.0
_cache: dict[str, tuple[Optional[dict[str, Any]], float]] = {}  # slot -> (value, expires_at)


def _invalidate_cache() -> None:
    _cache.clear()


def _slot_doc(slot: str) -> str:
    if slot not in SLOTS:
        raise ValueError(f"slot must be one of {tuple(SLOTS)}")
    return SLOTS[slot]


def _iso(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)


# ── registry CRUD ────────────────────────────────────────────────────────────

async def list_models(db: AsyncClient) -> list[dict[str, Any]]:
    docs = await db.collection(MODELS_COLLECTION).get()
    out = []
    for d in docs:
        data = d.to_dict() or {}
        out.append({"id": d.id, **data, "updated_at": _iso(data.get("updated_at"))})
    out.sort(key=lambda m: m.get("label", m["id"]).lower())
    return out


async def get_model(db: AsyncClient, model_id: str) -> Optional[dict[str, Any]]:
    doc = await db.collection(MODELS_COLLECTION).document(model_id).get()
    if not doc.exists:
        return None
    data = doc.to_dict() or {}
    return {"id": doc.id, **data, "updated_at": _iso(data.get("updated_at"))}


async def upsert_model(
    db: AsyncClient,
    model_id: str,
    payload: dict[str, Any],
    updated_by: str = "unknown",
) -> dict[str, Any]:
    """Create or update a registry entry (one OpenRouter model you can switch to)."""
    slug = (payload.get("openrouter_slug") or "").strip()
    if not slug:
        raise ValueError("openrouter_slug is required")
    reasoning = payload.get("reasoning", "low")
    if reasoning not in VALID_REASONING:
        raise ValueError(f"reasoning must be one of {VALID_REASONING}")
    provider = (payload.get("provider") or "openrouter").strip().lower()
    if provider not in VALID_PROVIDERS:
        raise ValueError(f"provider must be one of {VALID_PROVIDERS}")

    now = datetime.now(timezone.utc)
    record = {
        "label": payload.get("label", model_id),
        "openrouter_slug": slug,
        "provider": provider,
        "supports_cache": bool(payload.get("supports_cache", False)),
        "reasoning": reasoning,
        "enabled": bool(payload.get("enabled", True)),
        "updated_at": now,
        "updated_by": updated_by,
    }
    await db.collection(MODELS_COLLECTION).document(model_id).set(record, merge=True)
    _invalidate_cache()  # this model might be the active one
    return {"id": model_id, **record, "updated_at": _iso(now)}


async def delete_model(db: AsyncClient, model_id: str) -> dict[str, Any]:
    await db.collection(MODELS_COLLECTION).document(model_id).delete()
    # If the deleted model was active, the selection now resolves back to "auto".
    _invalidate_cache()
    return {"status": "deleted", "id": model_id}


# ── active selection ─────────────────────────────────────────────────────────

async def get_active_selection(db: AsyncClient, slot: str = "chat") -> dict[str, Any]:
    """Raw selection record: {"model_id": "auto"|<id>, "updated_at", "updated_by"}."""
    doc = await db.collection(RUNTIME_COLLECTION).document(_slot_doc(slot)).get()
    if not doc.exists:
        return {"model_id": AUTO}
    data = doc.to_dict() or {}
    return {
        "model_id": data.get("model_id", AUTO),
        "updated_at": _iso(data.get("updated_at")),
        "updated_by": data.get("updated_by"),
    }


async def set_active(
    db: AsyncClient, model_id: str, by: str = "unknown", slot: str = "chat",
) -> dict[str, Any]:
    """Set the live chat model. Pass "auto" to restore per-language routing.

    A non-auto id must point at an enabled registry entry — guards against
    activating a typo or a disabled model.
    """
    doc_id = _slot_doc(slot)
    model_id = (model_id or AUTO).strip()
    if model_id != AUTO:
        entry = await get_model(db, model_id)
        if not entry:
            raise ValueError(f"model {model_id!r} is not in the registry")
        if not entry.get("enabled", True):
            raise ValueError(f"model {model_id!r} is disabled")

    now = datetime.now(timezone.utc)
    await db.collection(RUNTIME_COLLECTION).document(doc_id).set(
        {"model_id": model_id, "updated_at": now, "updated_by": by}
    )
    _invalidate_cache()
    logger.info("chat_model_active_set", model_id=model_id, by=by, slot=slot)
    return {"model_id": model_id, "updated_at": _iso(now), "updated_by": by}


async def resolve_active_model(db: AsyncClient, slot: str = "chat") -> Optional[dict[str, Any]]:
    """Selector for llm.py. Cached for a few seconds.

    Returns None when routing should stay automatic (per-language), or
    {"id", "slug", "provider", "supports_cache", "reasoning"} when a specific
    model is forced.
    """
    now = time.monotonic()
    hit = _cache.get(slot)
    if hit and now < hit[1]:
        return hit[0]

    resolved = await _resolve_uncached(db, slot)
    _cache[slot] = (resolved, now + _CACHE_TTL_SECONDS)
    return resolved


async def _resolve_uncached(db: AsyncClient, slot: str = "chat") -> Optional[dict[str, Any]]:
    selection = await get_active_selection(db, slot)
    model_id = selection.get("model_id", AUTO)
    if model_id == AUTO:
        return None

    entry = await get_model(db, model_id)
    if not entry or not entry.get("enabled", True):
        # Stale/disabled selection — fail safe to automatic routing.
        logger.warning("chat_model_active_unresolvable", model_id=model_id, slot=slot)
        return None

    return {
        "id": model_id,
        "slug": entry["openrouter_slug"],
        "provider": (entry.get("provider") or "openrouter"),
        "supports_cache": bool(entry.get("supports_cache", False)),
        "reasoning": entry.get("reasoning", "low"),
    }
