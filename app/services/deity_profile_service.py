# app/services/deity_profile_service.py
#
# Firestore overlay for the per-deity identity layer (Phase B of the per-deity
# prompt layer). [R-H47] deity_mappings/{god} holds each god's WHOLE persona and is
# its one home; the code personas (prompt_deities, built from the code copy
# prompt_snapshot/personas.json) are only the base it is laid on and the fallback.
# A panel edit takes effect immediately (no redeploy).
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
# OVERLAY IS PER-FIELD: a field that is absent / empty inherits the code copy, so
# you cannot "clear" a field to empty from the panel (edit it to new text instead).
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
    normalize_god_key,
    resolve_persona,
    scriptures_from_list,
)
from app.utils.logging import get_logger

logger = get_logger(__name__)

COLLECTION = "deity_mappings"
# [R-H47] The per-version god files (deity_personas_v22 / _v23, laid on top for the
# v22 / v23 flows) were folded into deity_mappings on 19 Nov 2026; every prompt
# version reads this one record per god.

# Persona string fields overlaid verbatim when present + non-empty.
_STR_FIELDS = ("display_name", "identity", "personality", "format_example", "behavior_overrides", "examples", "companion_examples", "practice_source",
               "practice_source_hi", "practice_source_hinglish")
_VERBATIM = ("identity", "personality", "format_example", "behavior_overrides", "practice_source",
             "practice_source_hi", "practice_source_hinglish")

# Short TTL cache (read on every chat turn, changed rarely from the admin panel).
_CACHE_TTL_SECONDS = 5.0
_cache: dict[str, tuple[float, Optional[dict]]] = {}


def invalidate_cache(god: str | None = None) -> None:
    """Drop cached overlay records — call after any admin persona write."""
    if god is None:
        _cache.clear()
        return
    _cache.pop(normalize_god_key(god), None)


# ── pure parsing / overlay (unit-testable, no Firestore) ─────────────────────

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
            changes[f] = v if f in _VERBATIM else v.strip()
    allowed = scriptures_from_list(record.get("allowed_scriptures"))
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

async def _get_record(db, key: str) -> Optional[dict]:
    doc = await db.collection(COLLECTION).document(key).get()
    if not doc.exists:
        return None
    return doc.to_dict() or {}


async def _get_record_cached(db, key: str) -> Optional[dict]:
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now < hit[0]:
        return hit[1]
    record = await _get_record(db, key)
    _cache[key] = (now + _CACHE_TTL_SECONDS, record)
    return record


async def overlay_persona(db, god: str | None, persona: DeityPersona,
                          fallback: dict | None = None) -> tuple[DeityPersona, bool]:
    """Overlay the Firestore record for `god` onto a code persona.

    Returns (persona, overridden). Cached briefly. On a read failure the `fallback`
    record (the code copy of the live persona, [R-H43]) is laid on instead; without
    one the input persona is returned unchanged (overridden=False)."""
    key = normalize_god_key(god)
    if not key:
        return persona, False
    try:
        record = await _get_record_cached(db, key)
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
