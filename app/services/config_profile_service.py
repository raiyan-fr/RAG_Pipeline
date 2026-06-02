# app/services/config_profile_service.py
#
# Named prompt bundle service — controls what Gemini is told to do.
#
# Each profile in Firestore `config_profiles` bundles:
#   system_prompt + augmented_query_template + greeting_template
# Live editing via admin panel takes effect immediately (no redeploy).
#
# resolve_active_profile(db, user_tier) — the selector called by llm.py:
#   Priority: festival(active) → subscription(active, user_tier match) → base(active)
#   Returns None if no profile matches (llm.py then uses hardcoded fallbacks).
#
# upsert_profile(): activating a festival profile automatically deactivates
#   other festival profiles (only one festival active at a time).
#   Base profiles don't auto-deactivate each other — llm.py picks the first match.
#
# delete_profile(): "default" profile cannot be deleted (safety guard).

"""Config profile service — named prompt bundles.

A profile bundles together system_prompt + augmented_query_template +
greeting_template under a single named identity like "default" or "diwali".
LLM reads the ACTIVE profile on every user query (via llm.py
_load_prompt_config).

Firestore collection `config_profiles/{profile_id}`:
  {
    "id":           str,     # e.g. "default", "diwali", "navratri"
    "name":         str,     # e.g. "Default", "Diwali Special"
    "type":         str,     # "base" | "festival" | "subscription"
    "users":        str,     # "all" | "premium" | "free"
    "description":  str,
    "active":       bool,
    "system_prompt": str,
    "augmented_query_template": str,
    "greeting_template": str,
    "created_at":   datetime,
    "updated_at":   datetime,
    "updated_by":   str,
  }

Active-selection rule (matches llm.py expectations):
  priority = festival(active) → subscription(active, matches user tier) → base(active)
  Only the "base" tier default is guaranteed to always exist.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from google.cloud.firestore_v1 import AsyncClient
from google.cloud.firestore_v1 import FieldFilter

from app.utils.logging import get_logger

logger = get_logger(__name__)


COLLECTION = "config_profiles"
VALID_TYPES = ("base", "festival", "subscription")
VALID_USER_SCOPES = ("all", "premium", "free")


async def list_profiles(db: AsyncClient) -> list[dict[str, Any]]:
    docs = await db.collection(COLLECTION).get()
    out = []
    for d in docs:
        data = d.to_dict() or {}
        out.append({
            "id": d.id,
            "name": data.get("name", d.id),
            "type": data.get("type", "base"),
            "users": data.get("users", "all"),
            "description": data.get("description", ""),
            "active": bool(data.get("active", False)),
            "system_prompt": data.get("system_prompt", ""),
            "augmented_query_template": data.get("augmented_query_template", ""),
            "greeting_template": data.get("greeting_template", ""),
            "updated_at": _iso(data.get("updated_at")),
            "updated_by": data.get("updated_by"),
        })
    # Stable ordering: base first, then festivals/subs alphabetically
    out.sort(key=lambda p: (0 if p["type"] == "base" else 1, p["id"]))
    return out


async def get_profile(db: AsyncClient, profile_id: str) -> Optional[dict[str, Any]]:
    doc = await db.collection(COLLECTION).document(profile_id).get()
    if not doc.exists:
        return None
    data = doc.to_dict() or {}
    return {"id": doc.id, **data, "updated_at": _iso(data.get("updated_at"))}


async def upsert_profile(
    db: AsyncClient,
    profile_id: str,
    payload: dict[str, Any],
    updated_by: str = "unknown",
) -> dict[str, Any]:
    """Create or update a profile. Activating a profile deactivates others of
    the same type (except "base" — default is always-on unless an override wins)."""
    if payload.get("type") and payload["type"] not in VALID_TYPES:
        raise ValueError(f"type must be one of {VALID_TYPES}")
    if payload.get("users") and payload["users"] not in VALID_USER_SCOPES:
        raise ValueError(f"users must be one of {VALID_USER_SCOPES}")

    now = datetime.now(timezone.utc)
    record = {
        "name": payload.get("name", profile_id),
        "type": payload.get("type", "base"),
        "users": payload.get("users", "all"),
        "description": payload.get("description", ""),
        "active": bool(payload.get("active", False)),
        "system_prompt": payload.get("system_prompt", ""),
        "augmented_query_template": payload.get("augmented_query_template", ""),
        "greeting_template": payload.get("greeting_template", ""),
        "updated_at": now,
        "updated_by": updated_by,
    }

    # If activating a festival, deactivate other festivals (at most one festival at a time)
    if record["active"] and record["type"] == "festival":
        siblings = await db.collection(COLLECTION).where(filter=FieldFilter("type", "==", "festival")).where(filter=FieldFilter("active", "==", True)).get()
        for s in siblings:
            if s.id != profile_id:
                await s.reference.update({"active": False, "updated_at": now})

    await db.collection(COLLECTION).document(profile_id).set(record, merge=True)
    return {"id": profile_id, **record, "updated_at": _iso(now)}


async def delete_profile(db: AsyncClient, profile_id: str) -> dict[str, Any]:
    if profile_id == "default":
        raise ValueError("Cannot delete the default profile")
    await db.collection(COLLECTION).document(profile_id).delete()
    return {"status": "deleted", "id": profile_id}


async def toggle_active(db: AsyncClient, profile_id: str, active: bool, by: str) -> dict[str, Any]:
    prof = await get_profile(db, profile_id)
    if not prof:
        raise ValueError(f"profile {profile_id} not found")
    return await upsert_profile(db, profile_id, {**prof, "active": active}, updated_by=by)


async def resolve_active_profile(
    db: AsyncClient, user_tier: str = "all",
) -> Optional[dict[str, Any]]:
    """The selector used by llm.py. Priority:
       1. Active festival (any user tier)
       2. Active subscription matching user_tier
       3. Active base profile (usually "default")
    Returns the full profile record or None if nothing matches.
    """
    # 1. Festival
    fest = await db.collection(COLLECTION).where(filter=FieldFilter("type", "==", "festival")).where(filter=FieldFilter("active", "==", True)).limit(1).get()
    if fest:
        d = fest[0]
        data = d.to_dict() or {}
        return {"id": d.id, **data}

    # 2. Subscription matching tier
    if user_tier != "all":
        subs = await db.collection(COLLECTION).where(filter=FieldFilter("type", "==", "subscription")).where(filter=FieldFilter("active", "==", True)).get()
        for s in subs:
            data = s.to_dict() or {}
            if data.get("users") == user_tier:
                return {"id": s.id, **data}

    # 3. Base
    base = await db.collection(COLLECTION).where(filter=FieldFilter("type", "==", "base")).where(filter=FieldFilter("active", "==", True)).limit(1).get()
    if base:
        d = base[0]
        data = d.to_dict() or {}
        return {"id": d.id, **data}

    return None


def _iso(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)
