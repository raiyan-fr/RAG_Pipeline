# app/services/chat_settings_service.py
#
# Runtime chat settings — flags that control chat behaviour, flippable from the
# admin panel WITHOUT a redeploy.
#
# TWO INDEPENDENT SCOPES:
#   "test" — governs the admin RAG panel preview (/admin/api/profiles/test).
#   "live" — governs the real app chat (/ws/chat).
# Each scope carries its own copy of every flag, so you can tune + verify a
# setting in the panel (test scope) and, once happy, flip it for real users
# (live scope) — independently, never coupled.
#
# Firestore location:
#   runtime_config/chat_settings   — one doc, shape:
#     { "test": {rag_enabled, show_verse_numbers, return_chat_enabled},
#       "live": {rag_enabled, show_verse_numbers, return_chat_enabled},
#       updated_at, updated_by }
#
# Flags (per scope):
#   rag_enabled (bool, default True) — MASTER retrieval switch. False → the chat
#       path skips retrieval and passes chunks=[] (pure LLM-direct). Everything
#       downstream (grounding, sanitizer, sources) is gated on chunks, so this one
#       field cleanly switches the whole pipeline for that scope.
#   show_verse_numbers (bool, default True) — False → strip the chapter.verse
#       number from citation lines before display.
#   return_chat_enabled (bool, default OFF for live, ON for test) — a returning
#       person gets the return chat (return_flow.py) on whichever profile is live.
#       Works on every profile that runs the V23 flow; older profiles ignore it.
#   verse_retry (bool, default OFF) — a held verse reply whose verse is not in the
#       passages asks the model once more ([R-H14]). Live 11-17 Nov 2026 it fixed
#       1 of 70 and cost ~3 s each time, so it ships off; on = the old behaviour.
#   early_search (bool, default OFF) — /ws/chat starts the book search alongside the
#       planner instead of after it ([R-H15]); same query, same chunks, ~1.3 s sooner
#       on a verse turn. A search for a turn that is not the verse step is cancelled.
#   verse_stream (bool, default OFF) — a verse reply whose search ran on the god's
#       verse-level books (verse_books) streams instead of being held whole; the verse
#       check runs after and logs misses ([R-H18] step 1).
#   practice_lang (bool, default OFF) — the practice step gets the god's practice map in
#       the chat's language (practice_source_hi / _hinglish), English when missing.
#   verse_choice_v2 (bool, default OFF) — a passage this person was already quoted (this
#       god, any chat) is swapped for a fresh one that fits about as well ([R-H21]).
#   risk_judge (bool, default OFF) — a small model call per message judges suicide risk
#       alongside the crisis patterns ([R-H69]): level 3 = the fixed helpline reply, level 2 =
#       the god answers with care and gives the number. Off = patterns only, as before.
#
# resolve_*(db, scope) — selectors called on each chat turn, cached in-process for
#   _CACHE_TTL_SECONDS; any write busts the cache. Fails safe to defaults on any
#   Firestore error so a settings hiccup can never take chat offline.

"""Runtime chat settings service — independent test/live scopes."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Optional

from google.cloud.firestore_v1 import AsyncClient

from app.utils.logging import get_logger

logger = get_logger(__name__)

RUNTIME_COLLECTION = "runtime_config"
SETTINGS_DOC = "chat_settings"

SCOPES = ("test", "live")
_DEFAULTS: dict[str, bool] = {"rag_enabled": True, "show_verse_numbers": True, "return_chat_enabled": False,
                              "verse_retry": False, "early_search": False, "verse_books": False,
                              "verse_stream": False, "practice_lang": False,
                              "verse_choice_v2": False, "risk_judge": False,
                              "care_return": False, "stream_filter": False,
                              # Win trophies (plan v2, 2026-11-23): off for real users until turned on.
                              "trophies_enabled": False}
# The panel preview tries the return chat before real users do.
_SCOPE_DEFAULTS: dict[str, dict[str, bool]] = {"test": {"return_chat_enabled": True, "trophies_enabled": True}}

# Short TTL: changes rarely (manual panel action) but is read on every chat turn.
_CACHE_TTL_SECONDS = 5.0
_cache: dict[str, Any] = {"value": None, "expires_at": 0.0}


def _invalidate_cache() -> None:
    _cache["value"] = None
    _cache["expires_at"] = 0.0


def _iso(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)


def _coerce_scope(raw: Any, legacy: Optional[dict] = None, scope: Optional[str] = None) -> dict[str, bool]:
    """Normalise one scope's stored map into the full flag set, filling defaults.
    `legacy` supplies pre-scope flat fields (older doc shape) as a fallback."""
    raw = raw if isinstance(raw, dict) else {}
    legacy = legacy or {}
    out: dict[str, bool] = {}
    for key, default in _DEFAULTS.items():
        if key in raw:
            out[key] = bool(raw[key])
        elif key in legacy:  # migrate a flat legacy field into this scope
            out[key] = bool(legacy[key])
        else:
            out[key] = _SCOPE_DEFAULTS.get(scope or "", {}).get(key, default)
    return out


async def get_settings(db: AsyncClient) -> dict[str, Any]:
    """Full settings record (both scopes + metadata), for the admin panel."""
    doc = await db.collection(RUNTIME_COLLECTION).document(SETTINGS_DOC).get()
    data = (doc.to_dict() or {}) if doc.exists else {}
    # Legacy flat fields (pre-scope doc) seed the LIVE scope so an old doc keeps
    # controlling real users; the test scope just starts at defaults.
    legacy = {k: data[k] for k in _DEFAULTS if k in data}
    return {
        "test": _coerce_scope(data.get("test"), scope="test"),
        "live": _coerce_scope(data.get("live"), legacy=legacy, scope="live"),
        "updated_at": _iso(data.get("updated_at")),
        "updated_by": data.get("updated_by"),
    }


async def update_settings(
    db: AsyncClient,
    scope: str,
    *,
    rag_enabled: Optional[bool] = None,
    show_verse_numbers: Optional[bool] = None,
    return_chat_enabled: Optional[bool] = None,
    verse_retry: Optional[bool] = None,
    early_search: Optional[bool] = None,
    verse_books: Optional[bool] = None,
    verse_stream: Optional[bool] = None,
    practice_lang: Optional[bool] = None,
    verse_choice_v2: Optional[bool] = None,
    risk_judge: Optional[bool] = None,
    care_return: Optional[bool] = None,
    stream_filter: Optional[bool] = None,
    trophies_enabled: Optional[bool] = None,
    by: str = "unknown",
) -> dict[str, Any]:
    """Patch one or more flags on ONE scope ("test" or "live"). Read-modify-write
    (not merge) so the other scope is never clobbered. Only fields passed change."""
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {SCOPES}, got {scope!r}")

    # Start from current full settings so we preserve the other scope exactly.
    # ponytail: read-then-write, no transaction: two saves in the same instant (one panel
    # operator, saves on click) could lose one. Wrap in a Firestore transaction if that ever shows.
    current = await get_settings(db)
    doc_data: dict[str, Any] = {s: current[s] for s in SCOPES}
    if rag_enabled is not None:
        doc_data[scope]["rag_enabled"] = bool(rag_enabled)
    if show_verse_numbers is not None:
        doc_data[scope]["show_verse_numbers"] = bool(show_verse_numbers)
    if return_chat_enabled is not None:
        doc_data[scope]["return_chat_enabled"] = bool(return_chat_enabled)
    if verse_retry is not None:
        doc_data[scope]["verse_retry"] = bool(verse_retry)
    if early_search is not None:
        doc_data[scope]["early_search"] = bool(early_search)
    if verse_books is not None:
        doc_data[scope]["verse_books"] = bool(verse_books)
    if verse_stream is not None:
        doc_data[scope]["verse_stream"] = bool(verse_stream)
    if practice_lang is not None:
        doc_data[scope]["practice_lang"] = bool(practice_lang)
    if verse_choice_v2 is not None:
        doc_data[scope]["verse_choice_v2"] = bool(verse_choice_v2)
    if risk_judge is not None:
        doc_data[scope]["risk_judge"] = bool(risk_judge)
    if care_return is not None:
        doc_data[scope]["care_return"] = bool(care_return)
    if stream_filter is not None:
        doc_data[scope]["stream_filter"] = bool(stream_filter)
    if trophies_enabled is not None:
        doc_data[scope]["trophies_enabled"] = bool(trophies_enabled)
    doc_data["updated_at"] = datetime.now(timezone.utc)
    doc_data["updated_by"] = by

    await db.collection(RUNTIME_COLLECTION).document(SETTINGS_DOC).set(doc_data)
    _invalidate_cache()
    logger.info(
        "chat_settings_updated",
        scope=scope,
        rag_enabled=rag_enabled,
        show_verse_numbers=show_verse_numbers,
        return_chat_enabled=return_chat_enabled,
        verse_retry=verse_retry,
        early_search=early_search,
        verse_books=verse_books,
        verse_stream=verse_stream,
        practice_lang=practice_lang,
        verse_choice_v2=verse_choice_v2,
        risk_judge=risk_judge,
        care_return=care_return,
        stream_filter=stream_filter,
        trophies_enabled=trophies_enabled,
        by=by,
    )
    return await get_settings(db)


async def resolve_settings(db: AsyncClient, scope: str) -> dict[str, bool]:
    """Resolved flags for ONE scope. Cached; fails safe to defaults."""
    if scope not in SCOPES:
        scope = "live"
    now = time.monotonic()
    if _cache["value"] is None or now >= _cache["expires_at"]:
        try:
            s = await get_settings(db)
            value = {sc: _coerce_scope(s.get(sc), scope=sc) for sc in SCOPES}
        except Exception as exc:  # noqa: BLE001
            logger.warning("chat_settings_resolve_failed_using_defaults", error=str(exc))
            value = {sc: dict(_DEFAULTS) for sc in SCOPES}
        _cache["value"] = value
        _cache["expires_at"] = now + _CACHE_TTL_SECONDS
    return _cache["value"][scope]


async def resolve_rag_enabled(db: AsyncClient, scope: str = "live") -> bool:
    """Master retrieval switch for a scope ("live" app or "test" panel)."""
    return (await resolve_settings(db, scope))["rag_enabled"]


async def resolve_show_verse_numbers(db: AsyncClient, scope: str = "live") -> bool:
    return (await resolve_settings(db, scope))["show_verse_numbers"]


async def resolve_return_chat_enabled(db: AsyncClient, scope: str = "live") -> bool:
    """The return chat switch for a scope. A settings failure leaves it off."""
    return (await resolve_settings(db, scope))["return_chat_enabled"]


async def resolve_verse_retry(db: AsyncClient, scope: str = "live") -> bool:
    """The verse retry switch for a scope ([R-H14]). A settings failure leaves it off."""
    return (await resolve_settings(db, scope))["verse_retry"]


async def resolve_early_search(db: AsyncClient, scope: str = "live") -> bool:
    """The early search switch for a scope ([R-H15]). A settings failure leaves it off."""
    return (await resolve_settings(db, scope))["early_search"]


async def resolve_verse_books(db: AsyncClient, scope: str = "live") -> bool:
    """[R-H48] Search each god's deity_mappings.verse_books instead of allowed_books.
    A settings failure leaves it off."""
    return (await resolve_settings(db, scope))["verse_books"]


async def resolve_verse_stream(db: AsyncClient, scope: str = "live") -> bool:
    """[R-H18] Stream verse replies whose search used verse-level books. A settings
    failure leaves it off (the reply is held, as before)."""
    return (await resolve_settings(db, scope))["verse_stream"]


async def resolve_practice_lang(db: AsyncClient, scope: str = "live") -> bool:
    """The practice map in the chat's language. A settings failure leaves it off (English map)."""
    return (await resolve_settings(db, scope))["practice_lang"]


async def resolve_verse_choice_v2(db: AsyncClient, scope: str = "live") -> bool:
    """[R-H21] Skip passages this person was already quoted. A settings failure leaves
    it off (today's search)."""
    return (await resolve_settings(db, scope))["verse_choice_v2"]


async def resolve_risk_judge(db: AsyncClient, scope: str = "live") -> bool:
    """[R-H69] The AI risk judge for a scope. A settings failure leaves it off (patterns only)."""
    return (await resolve_settings(db, scope))["risk_judge"]


async def resolve_care_return(db: AsyncClient, scope: str = "live") -> bool:
    """[R-H75] The check-in when someone comes back after a crisis. A settings failure leaves it off."""
    return (await resolve_settings(db, scope))["care_return"]


async def resolve_stream_filter(db: AsyncClient, scope: str = "live") -> bool:
    """[R-H28] Drop promise / planet / revenge / forecast sentences before they are sent. A settings
    failure leaves it off (today's stream)."""
    return (await resolve_settings(db, scope))["stream_filter"]
