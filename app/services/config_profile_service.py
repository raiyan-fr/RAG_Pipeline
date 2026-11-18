# app/services/config_profile_service.py
#
# Named prompt bundle service — controls what Gemini is told to do.
#
# Each profile in Firestore `config_profiles` bundles:
#   system_prompt + augmented_query_template + greeting_template
# Live editing via admin panel takes effect immediately (no redeploy).
#
# resolve_live_prompt(db) — the selector called by llm.py: production BASE
#   pointer + production FESTIVAL pointer, composed. BOTH pointers are set
#   deliberately from Settings — never from the editor's `active` toggle. The
#   festival's system_prompt is appended to the base; it cannot change which base
#   is live, and the festival pointer is empty (no overlay) by default. None only
#   if even the base is unresolvable (llm.py then uses hardcoded fallbacks).
#
# resolve_active_profile(db) — the editor's working selection only (what the LLM
#   Prompt editor opens on, for ADMIN-PANEL TESTING). NOT what users get — that is
#   the two Settings pointers above. The editor previews the active base + active
#   festival COMBINED, mirroring production, so combos can be finalized first.
#
# upsert_profile(): PER-TYPE single-select `active` — activating a profile
#   deactivates only others of the SAME type, so an active base + active festival
#   coexist (for combined testing). This flag is purely the admin-panel test
#   selection; it never decides what real users get.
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

import time
from datetime import datetime, timezone
from typing import Any, Optional

from google.cloud.firestore_v1 import AsyncClient

from app.utils.logging import get_logger

logger = get_logger(__name__)


COLLECTION = "config_profiles"
VALID_TYPES = ("base", "festival", "subscription")
VALID_USER_SCOPES = ("all", "premium", "free")

# ── Live prompt = production BASE pointer + production FESTIVAL pointer ────────
# Two independent Settings-controlled pointers feed the live prompt every user
# request gets. NEITHER is the editor's `active` toggle — that is admin-panel test
# state only. Going live with a festival is always a deliberate Settings action,
# so an in-progress festival being tested in the panel can never leak to users.
#
#   1. BASE pointer (runtime_config/active_profile) — the deliberate foundation.
#      Defaults to v6 if unset/dangling.
#
#   2. FESTIVAL pointer (runtime_config/active_festival) — optional overlay. When
#      set, the chosen festival profile LAYERS ON TOP of the base (its
#      system_prompt is appended; non-empty query/greeting templates override the
#      base's). Empty by default → no overlay. Cannot change which base is live.
#
# So users get: base alone (default), or base + the one chosen festival.
RUNTIME_COLLECTION = "runtime_config"
ACTIVE_PROFILE_DOC = "active_profile"      # base pointer
FESTIVAL_PROFILE_DOC = "active_festival"   # festival overlay pointer (optional)
# Canonical default + fallback everywhere: if the base pointer is unset or
# dangling, the live base is the live version, v26 ([R-H43], 18 Nov 2026; was v12).
# If even that profile is missing, llm.py uses the code snapshot (prompt_snapshot).
DEFAULT_PROFILE_ID = "v26"

# Short TTL cache (read on every chat turn, changed rarely from Settings/toggle).
_PROD_CACHE_TTL_SECONDS = 5.0
_prod_cache: dict[str, Any] = {"value": None, "expires_at": 0.0}
# The composed live prompt (base + festival overlay) — what llm.py actually uses.
_live_cache: dict[str, Any] = {"value": None, "expires_at": 0.0}


def _invalidate_prod_cache() -> None:
    _prod_cache["value"] = None
    _prod_cache["expires_at"] = 0.0
    _live_cache["value"] = None
    _live_cache["expires_at"] = 0.0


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

    # PER-TYPE SINGLE-SELECT: activating a profile deactivates only OTHER profiles
    # of the SAME type. So a base can be on at the same time as a festival (two
    # bases / two festivals cannot). This mirrors production — base + festival
    # compose — so the LLM Prompt editor can test the COMBINED base+festival output
    # before it is promoted to the live Settings pointers. `active` is purely the
    # admin-panel TEST selection; it never decides what real users get.
    # Read-modify in Python (not a `.where()` query) so the rule stays unit-testable.
    if record["active"]:
        siblings = await db.collection(COLLECTION).get()
        for s in siblings:
            if s.id == profile_id:
                continue
            sdata = s.to_dict() or {}
            if sdata.get("type", "base") == record["type"] and sdata.get("active"):
                await s.reference.update({"active": False, "updated_at": now})

    # [R-H43] Keep the version this save replaces.
    existing = await db.collection(COLLECTION).document(profile_id).get()
    if existing.exists:
        from app.services import prompt_snapshot  # noqa: PLC0415
        await prompt_snapshot.record_history(db, "profile", profile_id, existing.to_dict() or {})
    await db.collection(COLLECTION).document(profile_id).set(record, merge=True)
    # If this is the production profile, its edited content must go live promptly.
    _invalidate_prod_cache()
    return {"id": profile_id, **record, "updated_at": _iso(now)}


async def delete_profile(db: AsyncClient, profile_id: str) -> dict[str, Any]:
    if profile_id == "default":
        raise ValueError("Cannot delete the default profile")
    await db.collection(COLLECTION).document(profile_id).delete()
    _invalidate_prod_cache()  # in case the deleted profile was the production one
    return {"status": "deleted", "id": profile_id}


async def toggle_active(db: AsyncClient, profile_id: str, active: bool, by: str) -> dict[str, Any]:
    prof = await get_profile(db, profile_id)
    if not prof:
        raise ValueError(f"profile {profile_id} not found")
    return await upsert_profile(db, profile_id, {**prof, "active": active}, updated_by=by)


async def resolve_active_profile(
    db: AsyncClient, user_tier: str = "all",
) -> Optional[dict[str, Any]]:
    """The editor's working selection — what the LLM Prompt editor opens on for
    ADMIN-PANEL TESTING. Per-type single-select means a base and a festival can
    both be on; this prefers the active base (the foundation), falling back to any
    active profile. Returns None if nothing is toggled on.

    NOTE: this is NOT what users get, and the editor previews the active base AND
    active festival COMBINED. The live user prompt is the two Settings pointers —
    see resolve_live_prompt(). user_tier is accepted for backwards-compatible call
    sites and ignored.
    """
    docs = await db.collection(COLLECTION).get()
    actives = [{"id": d.id, **(d.to_dict() or {})} for d in docs if (d.to_dict() or {}).get("active")]
    if not actives:
        return None
    return next((p for p in actives if p.get("type", "base") == "base"), actives[0])


async def get_production_selection(db: AsyncClient) -> dict[str, Any]:
    """Raw production pointer: {"profile_id", "updated_at", "updated_by"}.

    Defaults to DEFAULT_PROFILE_ID when the pointer has never been set.
    """
    doc = await db.collection(RUNTIME_COLLECTION).document(ACTIVE_PROFILE_DOC).get()
    if not doc.exists:
        return {"profile_id": DEFAULT_PROFILE_ID}
    data = doc.to_dict() or {}
    return {
        "profile_id": data.get("profile_id", DEFAULT_PROFILE_ID),
        "updated_at": _iso(data.get("updated_at")),
        "updated_by": data.get("updated_by"),
    }


async def set_production_profile(
    db: AsyncClient, profile_id: str, by: str = "unknown",
) -> dict[str, Any]:
    """Set THE live prompt every user request uses (the Settings control).

    The target must exist as a profile — guards against pointing production at a
    typo. This is the ONLY thing that changes what users get; editing or toggling
    profiles in the editor does not.
    """
    profile_id = (profile_id or DEFAULT_PROFILE_ID).strip()
    prof = await get_profile(db, profile_id)
    if not prof:
        raise ValueError(f"profile {profile_id!r} does not exist")

    now = datetime.now(timezone.utc)
    await db.collection(RUNTIME_COLLECTION).document(ACTIVE_PROFILE_DOC).set(
        {"profile_id": profile_id, "updated_at": now, "updated_by": by}
    )
    _invalidate_prod_cache()
    logger.info("production_profile_set", profile_id=profile_id, by=by)
    return {"profile_id": profile_id, "updated_at": _iso(now), "updated_by": by}


async def get_festival_selection(db: AsyncClient) -> dict[str, Any]:
    """Raw festival overlay pointer: {"profile_id" (str|None), updated_at, updated_by}.

    Defaults to {"profile_id": None} (no overlay) when never set."""
    doc = await db.collection(RUNTIME_COLLECTION).document(FESTIVAL_PROFILE_DOC).get()
    if not doc.exists:
        return {"profile_id": None}
    data = doc.to_dict() or {}
    return {
        "profile_id": data.get("profile_id") or None,
        "updated_at": _iso(data.get("updated_at")),
        "updated_by": data.get("updated_by"),
    }


async def set_festival_profile(
    db: AsyncClient, profile_id: Optional[str], by: str = "unknown",
) -> dict[str, Any]:
    """Set (or clear) the live FESTIVAL overlay every user request gets — the
    second Settings control. Pass a falsy/empty profile_id to clear it (no
    overlay). A non-empty target must EXIST and be of type "festival" — guards
    against pointing the overlay at a base/typo. Like the base pointer, this is a
    deliberate go-live action; the editor's `active` toggle never sets it.
    """
    profile_id = (profile_id or "").strip() or None

    if profile_id is not None:
        prof = await get_profile(db, profile_id)
        if not prof:
            raise ValueError(f"profile {profile_id!r} does not exist")
        if prof.get("type") != "festival":
            raise ValueError(f"profile {profile_id!r} is not a festival profile")

    now = datetime.now(timezone.utc)
    await db.collection(RUNTIME_COLLECTION).document(FESTIVAL_PROFILE_DOC).set(
        {"profile_id": profile_id, "updated_at": now, "updated_by": by}
    )
    _invalidate_prod_cache()
    logger.info("festival_profile_set", profile_id=profile_id, by=by)
    return {"profile_id": profile_id, "updated_at": _iso(now), "updated_by": by}


async def resolve_production_profile(db: AsyncClient) -> Optional[dict[str, Any]]:
    """Selector used by llm.py for the live prompt. Cached briefly.

    Resolution is deterministic and override-free:
      pointer (runtime_config/active_profile) → that profile
      → DEFAULT_PROFILE_ID if the pointer is unset/dangling
      → None only if even that is missing (llm.py then uses the code snapshot).
    Festival/subscription `active` flags are intentionally NOT consulted — they
    can never override the live prompt.
    """
    now = time.monotonic()
    if _prod_cache["value"] is not None and now < _prod_cache["expires_at"]:
        return _prod_cache["value"]

    resolved = await _resolve_production_uncached(db)
    _prod_cache["value"] = resolved
    _prod_cache["expires_at"] = now + _PROD_CACHE_TTL_SECONDS
    return resolved


async def _resolve_production_uncached(db: AsyncClient) -> Optional[dict[str, Any]]:
    selection = await get_production_selection(db)
    pid = selection.get("profile_id", DEFAULT_PROFILE_ID)

    prof = await get_profile(db, pid)
    if prof:
        return prof

    # Pointer dangles (profile was deleted) → fall back to DEFAULT_PROFILE_ID.
    if pid != DEFAULT_PROFILE_ID:
        logger.warning("production_profile_missing_fell_back", missing=pid, fallback=DEFAULT_PROFILE_ID)
        prof = await get_profile(db, DEFAULT_PROFILE_ID)
        if prof:
            return prof

    logger.warning("production_profile_unresolvable", pid=pid)
    return None


async def resolve_live_prompt(db: AsyncClient) -> Optional[dict[str, Any]]:
    """THE prompt llm.py sends on every user query: production base pointer +
    production festival pointer, composed and cached (short TTL).

    Composition:
      - system_prompt:        base, then the festival's appended after it.
      - augmented_query_template / greeting_template: the festival's if it sets a
        non-empty one, else the base's (templates can't be concatenated safely).
      - id: "<base>+<festival>" when an overlay is applied, else just "<base>".

    Returns None only if even the base is unresolvable (llm.py then uses its
    hardcoded v4 fallback). Festival presence is optional.
    """
    now = time.monotonic()
    if _live_cache["value"] is not None and now < _live_cache["expires_at"]:
        return _live_cache["value"]

    composed = await _resolve_live_uncached(db)
    _live_cache["value"] = composed
    _live_cache["expires_at"] = now + _PROD_CACHE_TTL_SECONDS
    return composed


async def _resolve_live_uncached(db: AsyncClient) -> Optional[dict[str, Any]]:
    base = await _resolve_production_uncached(db)
    if not base:
        return None

    out = {
        "id": base.get("id", "unknown"),
        "system_prompt": base.get("system_prompt", ""),
        "augmented_query_template": base.get("augmented_query_template", ""),
        "greeting_template": base.get("greeting_template", ""),
    }

    fest_sel = await get_festival_selection(db)
    fest_id = fest_sel.get("profile_id")
    festival = await get_profile(db, fest_id) if fest_id else None
    if not festival:
        return out

    fest_sys = (festival.get("system_prompt") or "").strip()
    if fest_sys:
        out["system_prompt"] = (
            out["system_prompt"].rstrip() + "\n\n" + fest_sys
            if out["system_prompt"].strip() else fest_sys
        )
    fest_aug = (festival.get("augmented_query_template") or "").strip()
    if fest_aug:
        out["augmented_query_template"] = fest_aug
    fest_grt = (festival.get("greeting_template") or "").strip()
    if fest_grt:
        out["greeting_template"] = fest_grt

    out["id"] = f"{out['id']}+{festival.get('id', 'festival')}"
    logger.info("live_prompt_festival_overlay", base=base.get("id"), festival=festival.get("id"))
    return out


def _iso(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)
