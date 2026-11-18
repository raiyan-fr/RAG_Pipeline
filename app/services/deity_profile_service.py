# app/services/deity_profile_service.py
#
# Firestore overlay for the per-deity identity layer (Phase B of the per-deity
# prompt layer). The code personas in prompt_deities.py are the source-of-truth
# DEFAULTS; this service lets the admin panel override any persona field per
# deity from Firestore, taking effect immediately (no redeploy).
#
# STORAGE: persona overrides live on the SAME record as the retrieval mapping —
# deity_mappings/{canonical_god} — under persona-specific field names (identity,
# personality, allowed_scriptures, forbidden_scriptures, format_example,
# behavior_overrides; display_name is shared with the mapping). Retrieval fields
# (corpus_god / allowed_books / pooja_guide_books) are never touched here.
#
# KEYING: by the CANONICAL god id (prompt_deities.normalize_god_key), matching how
# llm.py resolves personas (chat god → normalize → canonical → overlay). So an
# admin edits deity_mappings/krishna, deity_mappings/khatoo_shyam, etc.
#
# OVERLAY IS PER-FIELD: only fields the admin actually set override the code, so
# code improvements to un-edited fields still reach production. There is NO full
# seed of the code personas into Firestore — Firestore holds only deltas. A field
# that is absent / empty inherits the code default. (Consequence: you cannot
# "clear" a code default to empty via the overlay — you edit it to new text or
# delete the whole override to revert. This is the intended, simple semantics.)
#
# NEW DEITIES: because overlay applies even when the god is unknown to the code
# (it overlays onto DEFAULT_PERSONA), an admin can define a brand-new deity purely
# in Firestore without a code deploy.

"""Per-field Firestore overlay for deity personas (code defaults + admin deltas)."""
from __future__ import annotations

import time
from dataclasses import replace
from typing import Any, Optional

from app.services.prompt_deities import (
    DeityPersona,
    Scripture,
    normalize_god_key,
    resolve_persona,
)
from app.utils.logging import get_logger

logger = get_logger(__name__)

COLLECTION = "deity_mappings"
# V22 (Aryaman 2026-10-10): a prompt version can have its OWN copy of each god file,
# stored as per-field deltas in deity_personas_<version>/{god} and laid ON TOP of the
# normal persona. Every version reads deity_mappings; only that version reads its own
# copy, so editing V22's god files never changes what live V20/V21 users get.
VERSIONED_PERSONA_VERSIONS = frozenset({"v22", "v23"})


def version_collection(version: str | None) -> str | None:
    """The Firestore collection for a version's own god files (None = no copy)."""
    return f"deity_personas_{version}" if version in VERSIONED_PERSONA_VERSIONS else None

# Persona string fields overlaid verbatim when present + non-empty.
_STR_FIELDS = ("display_name", "identity", "personality", "format_example", "behavior_overrides", "examples", "companion_examples", "practice_source")

# Short TTL cache (read on every chat turn, changed rarely from the admin panel).
_CACHE_TTL_SECONDS = 5.0
_cache: dict[str, tuple[float, Optional[dict]]] = {}


def invalidate_cache(god: str | None = None) -> None:
    """Drop cached overlay records — call after any admin persona write."""
    if god is None:
        _cache.clear()
        return
    key = normalize_god_key(god)
    for ckey in [k for k in _cache if k == key or k.endswith("/" + key)]:
        _cache.pop(ckey, None)


# ── pure parsing / overlay (unit-testable, no Firestore) ─────────────────────

def _parse_scriptures(raw: Any) -> Optional[tuple[Scripture, ...]]:
    """Parse a stored allowed_scriptures list into Scripture objects.

    Accepts either bare strings or {name, addressed_to?, about_deity?} dicts.
    Returns None when absent/empty/invalid so the code default is inherited.
    """
    if not isinstance(raw, list) or not raw:
        return None
    out: list[Scripture] = []
    for item in raw:
        if isinstance(item, str):
            name = item.strip()
            if name:
                out.append(Scripture(name))
        elif isinstance(item, dict):
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            out.append(Scripture(
                name,
                addressed_to=str(item.get("addressed_to", "") or "").strip(),
                about_deity=bool(item.get("about_deity", False)),
            ))
    return tuple(out) or None


def _parse_str_list(raw: Any) -> Optional[tuple[str, ...]]:
    if not isinstance(raw, list) or not raw:
        return None
    out = tuple(str(x).strip() for x in raw if str(x).strip())
    return out or None


def overlay_from_record(persona: DeityPersona, record: dict) -> tuple[DeityPersona, bool]:
    """Overlay a Firestore record's persona fields onto a code persona.

    Returns (persona, overridden). Only fields present + non-empty in the record
    override the code; everything else is inherited. Non-string / malformed values
    are ignored (defensive against mock/garbage records).
    """
    if not isinstance(record, dict):
        return persona, False
    changes: dict[str, Any] = {}
    for f in _STR_FIELDS:
        v = record.get(f)
        if isinstance(v, str) and v.strip():
            changes[f] = v if f in ("identity", "personality", "format_example", "behavior_overrides", "practice_source") else v.strip()
    allowed = _parse_scriptures(record.get("allowed_scriptures"))
    if allowed is not None:
        changes["allowed_scriptures"] = allowed
    forbidden = _parse_str_list(record.get("forbidden_scriptures"))
    if forbidden is not None:
        changes["forbidden_scriptures"] = forbidden
    if not changes:
        return persona, False
    return replace(persona, **changes), True


def extract_overrides(record: dict) -> dict:
    """Pull ONLY the persona-override fields out of a full deity_mappings record
    (drops retrieval fields corpus_god / allowed_books / etc.). Used by the admin
    API to show which fields are currently overridden."""
    if not isinstance(record, dict):
        return {}
    out: dict[str, Any] = {}
    for f in _STR_FIELDS:
        v = record.get(f)
        if isinstance(v, str) and v.strip():
            out[f] = v
    if isinstance(record.get("allowed_scriptures"), list) and record["allowed_scriptures"]:
        out["allowed_scriptures"] = record["allowed_scriptures"]
    if isinstance(record.get("forbidden_scriptures"), list) and record["forbidden_scriptures"]:
        out["forbidden_scriptures"] = record["forbidden_scriptures"]
    return out


# ── Firestore-backed resolution ──────────────────────────────────────────────

async def _get_record(db, key: str, collection: str = COLLECTION) -> Optional[dict]:
    doc = await db.collection(collection).document(key).get()
    if not doc.exists:
        return None
    return doc.to_dict() or {}


async def _get_record_cached(db, key: str, collection: str = COLLECTION) -> Optional[dict]:
    now = time.monotonic()
    ckey = key if collection == COLLECTION else f"{collection}/{key}"
    hit = _cache.get(ckey)
    if hit and now < hit[0]:
        return hit[1]
    record = await _get_record(db, key, collection)
    _cache[ckey] = (now + _CACHE_TTL_SECONDS, record)
    return record


async def overlay_persona(db, god: str | None, persona: DeityPersona,
                          version: str | None = None,
                          fallback: dict | None = None) -> tuple[DeityPersona, bool]:
    """Overlay the Firestore record for `god` onto a code persona.

    Returns (persona, overridden). Cached briefly. On a read failure the `fallback`
    record (the code copy of the live persona, [R-H43]) is laid on instead; without
    one the input persona is returned unchanged (overridden=False)."""
    key = normalize_god_key(god)
    if not key:
        return persona, False
    collection = COLLECTION
    if version is not None:
        collection = version_collection(version)
        if collection is None:
            return persona, False
    try:
        record = await _get_record_cached(db, key, collection)
    except Exception as exc:  # noqa: BLE001
        logger.warning("deity_overlay_read_failed", god=god, error=str(exc), fallback=bool(fallback))
        return overlay_from_record(persona, fallback) if fallback else (persona, False)
    if not record:
        return persona, False
    return overlay_from_record(persona, record)


async def resolve_effective_persona(db, god: str | None) -> tuple[DeityPersona, bool]:
    """Code persona (prompt_deities) with any Firestore overlay applied.

    Returns (persona, effective_known) where effective_known is True if the god is
    a known code deity OR has a Firestore override (so a Firestore-only deity is
    not treated as 'unknown')."""
    persona, code_known = resolve_persona(god)
    persona, overridden = await overlay_persona(db, god, persona)
    return persona, (code_known or overridden)
