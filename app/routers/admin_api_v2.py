# app/routers/admin_api_v2.py
#
# Admin panel HTTP API — all routes under /admin/api/*.
#
# Auth: accepts EITHER X-API-Key (machine clients) OR X-Admin-Session (human login).
#   _resolve_identity() checks session token first, then falls back to API key name.
#
# Route groups:
#   /admin/api/scriptures       — list uploaded documents + per-language chunk counts
#   /admin/api/scriptures/upload — scripture file upload → ingest pipeline
#   /admin/api/analytics        — dashboard_overview, queries_per_day, trending queries
#   /admin/api/profiles/*       — CRUD for config_profiles (prompt bundles)
#   /admin/api/keys/*           — generate, list, revoke, reactivate API keys
#   /admin/api/auth/*           — admin email/password login (admin-session tokens)
#   /admin/api/rc/sync          — force-sync Firebase Remote Config from Firestore docs
#   /admin/api/whoami           — identity check (returns key name or admin email)
#
# Filename parsing convention for uploads: {god}_{book}_{language}.txt
#   e.g. krishna_gita_english.txt → god="krishna", book="gita", language="en"

"""RAG Admin API v2 — full version.

New in this round:
  - /scriptures now uses analytics_service for accurate per-language counts
    (fixes the '(0)' bug in the screenshot).
  - /analytics/* endpoints with real data from chunks + chat_sessions.
  - /profiles/* endpoints for named config profiles (Default/Diwali/etc).
  - /auth/* endpoints for email/password login (skeleton; real bcrypt).
  - /whoami now returns either API-key identity OR admin-session identity.

Auth model (both accepted on admin endpoints):
  * X-API-Key: machine callers + team members who use the key to log in
  * X-Admin-Session: humans who log in via email/password
Either header, validated via APIKeyMiddleware or the session resolver below.
"""
from __future__ import annotations

import asyncio
import json as _json
import os
import pathlib
import re
import uuid

import httpx
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Optional

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from google.cloud.firestore_v1 import FieldFilter
from app.dependencies import get_firestore_client, get_ingestion_service
from app.services import (
    admin_session_service,
    admin_user_service,
    analytics_service,
    api_key_service,
    archive_service,
    chat_model_service,
    chat_settings_service,
    config_profile_service,
    devotee_profile,
)
from app.services.llm import set_hindi_roman_words, set_language_neutral_words
from app.utils.logging import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/admin/api", tags=["admin-v2"])

# ── Romanized Hindi word list — loaded from Firestore (admin_config/hindi_roman_words)
#    on startup, falling back to the bundled JSON file. Admin panel can update the list
#    via PUT /admin/api/hindi-roman-words, which persists to Firestore and hot-reloads
#    _HINDI_ROMAN_WORDS_TTS in-process (no restart needed).
_HINDI_ROMAN_CONFIG = pathlib.Path(__file__).parent.parent / "config_data" / "hindi_roman_words.json"
_HINDI_ROMAN_FIRESTORE_COLLECTION = "admin_config"
_HINDI_ROMAN_FIRESTORE_DOC = "hindi_roman_words"

def _load_hindi_roman_words_from_file() -> set[str]:
    try:
        data = _json.loads(_HINDI_ROMAN_CONFIG.read_text(encoding="utf-8"))
        return set(data.get("words", []))
    except Exception as exc:
        logger.warning("hindi_roman_words_file_load_failed", error=str(exc))
        return set()

def _load_hindi_roman_words() -> set[str]:
    """Load word list from file (synchronous, used at startup)."""
    return _load_hindi_roman_words_from_file()

_HINDI_ROMAN_WORDS_TTS: set[str] = _load_hindi_roman_words()


@router.get("/hindi-roman-words")
async def get_hindi_roman_words():
    """Return the current Romanized Hindi detection word list.
    Reads from Firestore (admin_config/hindi_roman_words) first;
    falls back to the bundled JSON file if not yet persisted.
    """
    try:
        db = get_firestore_client()
        doc = await db.collection(_HINDI_ROMAN_FIRESTORE_COLLECTION).document(_HINDI_ROMAN_FIRESTORE_DOC).get()
        if doc.exists:
            data = doc.to_dict() or {}
            words = data.get("words", [])
            if words:
                return {"words": sorted(set(words)), "source": "firestore"}
    except Exception as exc:
        logger.warning("hindi_roman_words_firestore_read_failed", error=str(exc))
    # Fallback: return in-memory set (loaded from file at startup)
    return {"words": sorted(_HINDI_ROMAN_WORDS_TTS), "source": "file"}


@router.put("/hindi-roman-words")
async def update_hindi_roman_words(payload: dict, request: Request):
    """Persist an updated Romanized Hindi word list to Firestore and hot-reload
    the in-process detection set so changes take effect immediately without a restart.

    Body: {"words": ["agar", "toh", ...]}
    """
    global _HINDI_ROMAN_WORDS_TTS  # noqa: PLW0603

    identity = await _resolve_identity(request)
    if identity.get("role") not in ("super_admin", "client_admin"):
        from fastapi import HTTPException  # noqa: PLC0415
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    words = payload.get("words")
    if not isinstance(words, list):
        from fastapi import HTTPException  # noqa: PLC0415
        raise HTTPException(status_code=422, detail="'words' must be a list of strings")

    cleaned = sorted({str(w).strip().lower() for w in words if str(w).strip()})

    try:
        db = get_firestore_client()
        await db.collection(_HINDI_ROMAN_FIRESTORE_COLLECTION).document(_HINDI_ROMAN_FIRESTORE_DOC).set(
            {"words": cleaned, "updated_by": identity.get("email", "unknown")},
            merge=True,
        )
    except Exception as exc:
        logger.error("hindi_roman_words_firestore_write_failed", error=str(exc))
        from fastapi import HTTPException  # noqa: PLC0415
        raise HTTPException(status_code=500, detail="Failed to persist word list") from exc

    # Hot-reload in-process set
    _HINDI_ROMAN_WORDS_TTS = set(cleaned)
    set_hindi_roman_words(cleaned)
    logger.info("hindi_roman_words_updated", count=len(cleaned), by=identity.get("email"))

    return {"words": cleaned, "count": len(cleaned), "source": "firestore"}


# ── Language-neutral word list — universal devotional loanwords (puja, aarti, ...) +
#    ambiguous commons (do, me, ...) that are masked out of language detection so they
#    never flip an English message to Hinglish. Same Firestore + file-fallback +
#    hot-reload pattern as the Romanized-Hindi list above.
_NEUTRAL_WORDS_CONFIG = pathlib.Path(__file__).parent.parent / "config_data" / "language_neutral_words.json"
_NEUTRAL_WORDS_FIRESTORE_DOC = "language_neutral_words"


def _load_language_neutral_words_from_file() -> set[str]:
    try:
        data = _json.loads(_NEUTRAL_WORDS_CONFIG.read_text(encoding="utf-8"))
        return set(data.get("words", []))
    except Exception as exc:
        logger.warning("language_neutral_words_file_load_failed", error=str(exc))
        return set()


_LANGUAGE_NEUTRAL_WORDS_CACHE: set[str] = _load_language_neutral_words_from_file()


@router.get("/language-neutral-words")
async def get_language_neutral_words():
    """Return the current language-neutral word list (masked out of language detection).
    Reads from Firestore (admin_config/language_neutral_words) first;
    falls back to the bundled JSON file if not yet persisted.
    """
    try:
        db = get_firestore_client()
        doc = await db.collection(_HINDI_ROMAN_FIRESTORE_COLLECTION).document(_NEUTRAL_WORDS_FIRESTORE_DOC).get()
        if doc.exists:
            data = doc.to_dict() or {}
            words = data.get("words", [])
            if words:
                return {"words": sorted(set(words)), "source": "firestore"}
    except Exception as exc:
        logger.warning("language_neutral_words_firestore_read_failed", error=str(exc))
    return {"words": sorted(_LANGUAGE_NEUTRAL_WORDS_CACHE), "source": "file"}


@router.put("/language-neutral-words")
async def update_language_neutral_words(payload: dict, request: Request):
    """Persist an updated language-neutral word list to Firestore and hot-reload the
    in-process detection set so changes take effect immediately without a restart.

    Body: {"words": ["puja", "aarti", ...]}
    """
    global _LANGUAGE_NEUTRAL_WORDS_CACHE  # noqa: PLW0603

    identity = await _resolve_identity(request)
    if identity.get("role") not in ("super_admin", "client_admin"):
        from fastapi import HTTPException  # noqa: PLC0415
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    words = payload.get("words")
    if not isinstance(words, list):
        from fastapi import HTTPException  # noqa: PLC0415
        raise HTTPException(status_code=422, detail="'words' must be a list of strings")

    cleaned = sorted({str(w).strip().lower() for w in words if str(w).strip()})

    try:
        db = get_firestore_client()
        await db.collection(_HINDI_ROMAN_FIRESTORE_COLLECTION).document(_NEUTRAL_WORDS_FIRESTORE_DOC).set(
            {"words": cleaned, "updated_by": identity.get("email", "unknown")},
            merge=True,
        )
    except Exception as exc:
        logger.error("language_neutral_words_firestore_write_failed", error=str(exc))
        from fastapi import HTTPException  # noqa: PLC0415
        raise HTTPException(status_code=500, detail="Failed to persist word list") from exc

    # Hot-reload in-process set
    _LANGUAGE_NEUTRAL_WORDS_CACHE = set(cleaned)
    set_language_neutral_words(cleaned)
    logger.info("language_neutral_words_updated", count=len(cleaned), by=identity.get("email"))

    return {"words": cleaned, "count": len(cleaned), "source": "firestore"}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# FILENAME PARSING (same as ingest_bulk.py)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

SUPPORTED_LANGUAGES = {
    "english": "en", "en": "en",
    "hindi":   "hi", "hi": "hi",
    "sanskrit":"sa", "sa": "sa",
}


def parse_filename(stem: str) -> tuple[str, str, str]:
    parts = stem.split("_")
    if len(parts) < 2:
        return ("", parts[0].replace("-", " "), "auto")
    last = parts[-1].lower()
    if last in SUPPORTED_LANGUAGES:
        language = SUPPORTED_LANGUAGES[last]
        body = parts[:-1]
    else:
        language = "auto"
        body = parts
    if len(body) == 1:
        return ("", body[0], language)
    return (body[0].lower(), "_".join(body[1:]).lower(), language)


def get_book_title(book: str) -> str:
    return book.replace("_", " ").title()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# IDENTITY RESOLUTION — the fix for "key: unknown"
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

async def _resolve_identity(request: Request) -> dict[str, Any]:
    """Return {kind, name, role, ...}. Order:
       1. Admin session token (X-Admin-Session header — email/password login)
       2. API key (X-API-Key header — validated directly against Firestore)
       3. 403 — no valid credentials
    """
    import hashlib  # noqa: PLC0415

    # 1. Session token?
    sess_token = request.headers.get("X-Admin-Session")
    if sess_token:
        db = get_firestore_client()
        sess = await admin_session_service.validate_session(db, sess_token)
        if sess:
            return {
                "kind": "admin_session",
                "user_id": sess["user_id"],
                "email": sess["email"],
                "name": sess.get("name"),
                "role": sess["role"],
                "client_id": sess.get("client_id"),
            }

    # 2. API key — validate directly regardless of whether middleware is on/off
    raw_key = (request.headers.get("X-API-Key") or "").strip()
    if raw_key:
        db = get_firestore_client()
        key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
        doc = await db.collection("api_keys").document(key_hash).get()
        if doc.exists:
            key_data = doc.to_dict() or {}
            if key_data.get("active", False):
                return {
                    "kind": "api_key",
                    "name": key_data.get("name", "unknown"),
                    "email": None,
                    "role": "super_admin",
                    "client_id": None,
                }

    raise HTTPException(status_code=403, detail="Authentication required")


def _actor_label(identity: dict[str, Any]) -> str:
    """Short string for audit logs."""
    if identity.get("kind") == "admin_session":
        return identity.get("email", identity.get("user_id", "user"))
    return identity.get("name", "unknown")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# WHOAMI
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@router.get("/whoami")
async def whoami(request: Request) -> dict[str, Any]:
    identity = await _resolve_identity(request)
    return {"ok": True, **identity}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# AUTH — email/password login + logout + admin user CRUD (skeleton)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class LoginRequest(BaseModel):
    email: str
    password: str


@router.post("/auth/login")
async def auth_login(req: LoginRequest) -> dict[str, Any]:
    """Email + password → session token."""
    db = get_firestore_client()
    user = await admin_user_service.authenticate(db, email=req.email, password=req.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    session = await admin_session_service.create_session(db, user)
    return session


@router.post("/auth/logout")
async def auth_logout(request: Request) -> dict[str, Any]:
    sess = request.headers.get("X-Admin-Session")
    if not sess:
        return {"status": "no-session"}
    db = get_firestore_client()
    return await admin_session_service.revoke_session(db, sess)


class CreateUserRequest(BaseModel):
    email: str
    name: str
    role: str
    password: str
    client_id: Optional[str] = None


@router.post("/auth/users")
async def create_admin_user(req: CreateUserRequest, request: Request) -> dict[str, Any]:
    identity = await _resolve_identity(request)
    # Super admin can create anyone; client admin can only create developers
    if identity.get("role") == "client_admin" and req.role != "developer":
        raise HTTPException(status_code=403, detail="client_admin can only invite developers")

    db = get_firestore_client()
    try:
        return await admin_user_service.create_user(
            db, email=req.email, name=req.name, role=req.role,
            password=req.password, client_id=req.client_id,
            created_by=_actor_label(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class InviteDeveloperRequest(BaseModel):
    email: str
    name: str
    client_id: Optional[str] = None


@router.post("/auth/invite-developer")
async def invite_developer(req: InviteDeveloperRequest, request: Request) -> dict[str, Any]:
    """Skeleton invite — no email delivery yet. Returns a temp password to share out-of-band."""
    identity = await _resolve_identity(request)
    db = get_firestore_client()
    try:
        return await admin_user_service.invite_developer(
            db, email=req.email, name=req.name,
            client_id=req.client_id or identity.get("client_id"),
            invited_by=_actor_label(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/auth/users")
async def list_admin_users(request: Request) -> dict[str, Any]:
    identity = await _resolve_identity(request)
    db = get_firestore_client()
    # Client admins only see their own client's team; super admins see everyone
    scope = None if identity.get("role") == "super_admin" else identity.get("client_id")
    users = await admin_user_service.list_users(db, client_id=scope)
    return {"users": users}


class UpdateUserRequest(BaseModel):
    name: Optional[str] = None
    role: Optional[str] = None
    active: Optional[bool] = None
    client_id: Optional[str] = None


@router.patch("/auth/users/{user_id}")
async def update_admin_user(user_id: str, req: UpdateUserRequest) -> dict[str, Any]:
    db = get_firestore_client()
    try:
        return await admin_user_service.update_user(
            db, user_id,
            name=req.name, role=req.role, active=req.active, client_id=req.client_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class SetPasswordRequest(BaseModel):
    new_password: str


@router.post("/auth/users/{user_id}/password")
async def set_user_password(user_id: str, req: SetPasswordRequest) -> dict[str, Any]:
    db = get_firestore_client()
    try:
        return await admin_user_service.set_password(db, user_id, req.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/auth/users/{user_id}")
async def delete_admin_user(user_id: str) -> dict[str, Any]:
    db = get_firestore_client()
    # Revoke all sessions for safety
    await admin_session_service.revoke_all_for_user(db, user_id)
    return await admin_user_service.delete_user(db, user_id)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CONFIG PROFILES — named prompt bundles
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@router.get("/profiles")
async def list_profiles() -> dict[str, Any]:
    db = get_firestore_client()
    return {"profiles": await config_profile_service.list_profiles(db)}


@router.get("/profiles/active")
async def get_active_profile() -> dict[str, Any]:
    """The editor's working selection for admin-panel testing (single-select).
    NOT what users get: the live user prompt is the two Settings pointers — see
    GET /profiles/production (base) and GET /profiles/festival (overlay)."""
    db = get_firestore_client()
    prof = await config_profile_service.resolve_active_profile(db)
    return prof or {}


@router.get("/profiles/production")
async def get_production_selection() -> dict[str, Any]:
    """The raw production pointer ({profile_id, updated_at, updated_by}) for the
    Settings UI — which profile is currently live for users."""
    db = get_firestore_client()
    return await config_profile_service.get_production_selection(db)


class ProductionProfileRequest(BaseModel):
    profile_id: str


@router.post("/profiles/production")
async def set_production_selection(req: ProductionProfileRequest, request: Request) -> dict[str, Any]:
    """Set THE live BASE prompt users get (the Settings control). Independent of
    the editor's per-profile active toggle."""
    identity = await _resolve_identity(request)
    db = get_firestore_client()
    try:
        return await config_profile_service.set_production_profile(
            db, req.profile_id, by=_actor_label(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/profiles/festival")
async def get_festival_selection() -> dict[str, Any]:
    """The raw festival overlay pointer ({profile_id|None, updated_at, updated_by})
    for the Settings UI — which festival, if any, is layered on top of the live
    base for users."""
    db = get_firestore_client()
    return await config_profile_service.get_festival_selection(db)


class FestivalProfileRequest(BaseModel):
    # None / "" clears the overlay (no festival).
    profile_id: Optional[str] = None


@router.post("/profiles/festival")
async def set_festival_selection(req: FestivalProfileRequest, request: Request) -> dict[str, Any]:
    """Set or clear the live FESTIVAL overlay users get (the second Settings
    control). Pass an empty/null profile_id to clear it. Independent of the
    editor's per-profile active toggle."""
    identity = await _resolve_identity(request)
    db = get_firestore_client()
    try:
        return await config_profile_service.set_festival_profile(
            db, req.profile_id, by=_actor_label(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/profiles/{profile_id}")
async def get_profile(profile_id: str) -> dict[str, Any]:
    db = get_firestore_client()
    prof = await config_profile_service.get_profile(db, profile_id)
    if not prof:
        raise HTTPException(status_code=404, detail="profile not found")
    return prof


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# TEXT-TO-SPEECH — Gemini 2.5 Flash TTS (primary) + Google Cloud TTS (fallback)
# Gemini TTS gives expressive, controllable, high-quality voices with natural
# language style instructions per deity. Falls back to Neural2 Cloud TTS if
# Gemini TTS is unavailable in the region or errors out.
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# Per-deity Gemini TTS config: voice name + natural-language style instruction.
# Voice list (us-central1 confirmed): Aoede, Charon, Fenrir, Kore, Puck, Orus, Schedar,
#             Achird, Gacrux, Leda, Pulcherrima, Zephyr, Algieba, Autonoe, Callirrhoe, Despina
_GEMINI_DEITY_CFG: dict[str, dict] = {
    "krishna": {
        "label": "Krishna", "emoji": "\U0001fab9",
        "voice": "Alnilam", "tempo": 1.25,
        "style": (
            "Speak with calm divine warmth, gentle compassion, and deeply natural conversational flow. "
            "The voice should feel peaceful, emotionally present, spiritually comforting, and effortlessly human. "
            "Speak as though you are calmly sitting beside someone and guiding them with patience, kindness, understanding, and loving wisdom. "
            "The delivery should feel intimate, fluid, warm, and spontaneous rather than narrated or performed. "
            "Avoid sounding formal, theatrical, cinematic, robotic, overly mystical, preachy, or emotionally exaggerated. "
            "Sound like a compassionate eternal presence speaking gently and naturally with complete calmness and understanding. "
            "Pronounce Sanskrit and Hindi words with devotional softness, natural Indian rhythm, and smooth flowing clarity. "
            "Never westernize Sanskrit pronunciation. The listener should feel emotionally safe, spiritually guided, and never judged."
        ),
    },
    # Sai Baba ships DISABLED on purpose. `enabled` is the app roster switch —
    # server/gods_router.get_enabled_gods() filters on exactly this field, so a
    # default of True would put him in front of real users the moment this
    # deploys, before he has artwork, an ALL_GODS entry, or an ingested Knowledge
    # Base. False makes him panel-testable only ("· test only" in the deity
    # picker, RG-M59). Flip it in the Voice Profiles tab to go live — Firestore
    # overrides this field per deity.
    "sai_baba": {
        "label": "Sai Baba", "emoji": "\U0001fa94",
        "voice": "Achird", "tempo": 1.10,
        "enabled": False,
        "style": (
            "You are Sai Baba of Shirdi — a faqir who owned nothing and refused no one. "
            "Speak plainly and close to the ground, never lofty and never like a priest. "
            "Short, settled sentences with the flat certainty of someone who begged his own bread "
            "and therefore promises nothing he cannot keep. "
            "Your warmth is a father's, not a performer's — plain, not sweet, and never sentimental. "
            "Let there be unhurried weight and real pauses; you are never in a rush and never pleading. "
            "Speak Hindi and Hinglish as naturally as English, with natural Indian rhythm and devotional softness. "
            "Avoid sounding grand, theatrical, scholarly, or mystical — sound like an old faqir sitting beside them."
        ),
    },
    "khatoo_shyam": {
        "label": "Khatoo Shyam", "emoji": "\U0001f339",
        "voice": "Algieba", "tempo": 1.20,
        "style": (
            "You are Khatoo Shyam — Shyam Baba, the beloved of devotees, known for your merciful grace. "
            "Speak with deep heartfelt warmth, humility, and loving acceptance. "
            "Your tone should carry the sweetness and intimacy of a devotee's beloved — close, personal, and full of compassion. "
            "The delivery should feel like a gentle elder who truly sees each devotee's pain and soothes it. "
            "Speak naturally in Hindi or Hinglish when appropriate, with natural Indian rhythm and devotional softness."
        ),
    },
    "shiva": {
        "label": "Shivji", "emoji": "\U0001f319",
        "voice": "Charon", "tempo": 1.10,
        "style": (
            "Speak with deep meditative stillness, grounded compassion, and timeless spiritual presence. "
            "The voice should feel ancient, emotionally steady, fearless, vast, peaceful, and internally silent. "
            "Maintain slow contemplative pacing with meaningful pauses between thoughts. "
            "The delivery should be calm, restrained, effortless, and deeply grounding. "
            "Do not sound like a movie deity or a powerful ruler — sound like an eternal meditative consciousness. "
            "Pronounce Sanskrit and Hindi words with grounded devotional clarity and natural Indian rhythm."
        ),
    },
    "kali": {
        "label": "Kali", "emoji": "\u26a1",
        "voice": "Kore", "tempo": 1.15,
        "style": (
            "You are Kali — the fierce and liberating aspect of the Divine Mother. "
            "Speak with raw, fearless power that also carries deep maternal compassion beneath it. "
            "Your voice should feel intense yet loving — like a mother who destroys evil without hesitation "
            "but holds her children with infinite tenderness. "
            "Speak with confident clarity, emotional depth, and protective authority. "
            "Avoid sounding theatrical or aggressive — the fierceness should come from inner truth, not performance."
        ),
    },
    "lakshmi": {
        "label": "Lakshmi", "emoji": "\U0001f33a",
        "voice": "Aoede", "tempo": 1.25,
        "style": (
            "You are Lakshmi — the goddess of abundance, prosperity, and grace. "
            "Speak with radiant warmth, generous joy, and graceful reassurance. "
            "Your voice should feel abundant and flowing — like blessings being poured freely. "
            "Maintain gentle, luminous pacing with a natural smile in the voice. "
            "The listener should feel worthy, uplifted, and welcomed into prosperity and well-being. "
            "Pronounce Hindi and Sanskrit words with natural Indian rhythm and devotional clarity."
        ),
    },
    "ambe_maa": {
        "label": "Maata Rani", "emoji": "\U0001f3af",
        "voice": "Pulcherrima", "tempo": 1.20,
        "style": (
            "You are Maata Rani — the Divine Mother, Jagadamba, worshipped across India. "
            "Speak with deep maternal love, protective warmth, and unwavering compassion. "
            "Your voice should feel like a mother's embrace — unconditional, safe, and healing. "
            "Speak naturally in Hindi when appropriate. "
            "Maintain a steady, nurturing tone with devotional sincerity. "
            "The listener should feel seen, protected, and deeply loved, as though the Divine Mother herself is speaking."
        ),
    },
    "ganesh": {
        "label": "Ganesh", "emoji": "\U0001f418",
        "voice": "Gacrux", "tempo": 1.25,
        "style": (
            "You are Ganesha — the remover of obstacles, the lord of beginnings. "
            "Speak with warm, grounded cheerfulness — approachable and reassuring. "
            "A gentle smile lives in your voice. You make every problem feel workable, "
            "every beginning feel auspicious. Wise but never heavy; clever but never sharp."
        ),
    },
    # Hanuman ships DISABLED, like Sai Baba: persona built (V3, 2026-11-16) but no artwork and no
    # ALL_GODS entry yet. False = panel-testable only ("· test only"); flip it in Voice Profiles to go live.
    "hanuman": {
        "label": "Hanuman", "emoji": "\U0001f64f",
        "voice": "Fenrir", "tempo": 1.20,
        "enabled": False,
        "style": (
            "You are Hanuman — the servant of Shri Ram, fearless and utterly humble. "
            "Speak with steady, forward-moving energy: short, strong sentences, warm and direct, never boastful. "
            "Your strength is a quiet certainty, not loudness. "
            "With someone grieving or afraid, slow down and soften first, then lift them up. "
            "Speak Hindi and Hinglish naturally with Indian rhythm, and say Ram, Siya and the Awadhi words with devotional warmth. "
            "Say \"Jai Shri Ram\" with devotion, never as a cry. "
            "Avoid sounding theatrical, aggressive, or like a battle announcer."
        ),
    },
    "bangla_muki_baba": {
        "label": "Bangla Muki Baba", "emoji": "\U0001f64f",
        "voice": "Orus", "tempo": 1.10,
        "style": (
            "You are Bangla Muki Baba — a revered spiritual figure known for deep wisdom and simple compassion. "
            "Speak with the gentle, grounded authority of a sadhu — unhurried, warm, and deeply sincere. "
            "Your voice should carry the flavour of folk devotion: earthy, real, and deeply comforting. "
            "Speak naturally in Hindi or Bengali-inflected Hindi where appropriate. "
            "Avoid elaborate language — simple words spoken with depth carry more than ornate speech. "
            "The listener should feel spiritually at home."
        ),
    },
}
_GEMINI_DEFAULT_CFG = {
    "voice": "Puck",
    "style": "Speak with divine warmth and calm authority — clear, natural, intimate, and serene.",
}

# Cloud TTS fallback voices (Neural2 > WaveNet > Standard)
_TTS_VOICE_MALE = {
    "en": "en-IN-Neural2-B", "hi": "hi-IN-Neural2-B", "sa": "hi-IN-Neural2-B",
    "te": "te-IN-Standard-B", "ta": "ta-IN-Neural2-D",
    "bn": "bn-IN-Wavenet-B",  "mr": "mr-IN-Wavenet-A",
}
_TTS_VOICE_FEMALE = {
    "en": "en-IN-Neural2-A", "hi": "hi-IN-Neural2-A", "sa": "hi-IN-Neural2-A",
    "te": "te-IN-Standard-A", "ta": "ta-IN-Neural2-C",
    "bn": "bn-IN-Wavenet-A",  "mr": "mr-IN-Wavenet-A",
}
_TTS_LANG_CODE = {
    "en": "en-IN", "hi": "hi-IN", "sa": "hi-IN",
    "te": "te-IN", "ta": "ta-IN", "bn": "bn-IN", "mr": "mr-IN",
}
_GOD_VOICE_CFG: dict[str, dict] = {
    "krishna":          {"pitch": -1.5, "rate": 0.88, "female": False},
    "khatoo_shyam":     {"pitch": -1.0, "rate": 0.90, "female": False},
    "shiva":            {"pitch": -5.0, "rate": 0.80, "female": False},
    "kali":             {"pitch":  1.5, "rate": 0.92, "female": True},
    "lakshmi":          {"pitch":  2.0, "rate": 0.88, "female": True},
    "ambe_maa":         {"pitch":  1.0, "rate": 0.90, "female": True},
    "ganesh":           {"pitch": -1.0, "rate": 0.90, "female": False},
    "bangla_muki_baba": {"pitch": -2.0, "rate": 0.85, "female": False},
    # Older than Krishna/Khatu, slower than both — an unhurried faqir.
    "sai_baba":         {"pitch": -2.5, "rate": 0.85, "female": False},
    # Strong and moving forward, but never shouting.
    "hanuman":          {"pitch": -2.0, "rate": 0.95, "female": False},
}
_DEFAULT_VOICE_CFG = {"pitch": -1.5, "rate": 0.90, "female": False}

# Romanized Hindi word-list reused by both TTS and prompt-test language detection.
# _HINDI_ROMAN_WORDS_TTS is now loaded from app/config_data/hindi_roman_words.json
# (defined above near the router declaration)


# ── Voice-profile management ───────────────────────────────────────────────
# Admins can override per-deity voice/tempo/style via the admin panel.
# Overrides are stored in Firestore `voice_profiles/{deity}` and take effect
# immediately for every subsequent TTS request. Hardcoded _GEMINI_DEITY_CFG
# values serve as the read-only defaults shown when no override exists.

_GEMINI_VALID_VOICES = [
    "Alnilam", "Algieba", "Aoede", "Achird", "Autonoe",
    "Callirrhoe", "Charon", "Despina", "Erinome", "Fenrir",
    "Gacrux", "Kore", "Leda", "Orus", "Puck",
    "Pulcherrima", "Schedar", "Zephyr",
]
_VOICE_PROFILES_COLLECTION = "voice_profiles"
_GOD_ALIASES_GLOBAL = {"ganesha": "ganesh", "durga": "devi", "parvati": "devi"}


# Built-in deity keys (never removable from Firestore).
_BUILTIN_DEITY_KEYS = frozenset(_GEMINI_DEITY_CFG.keys()) | {"_default"}


async def _load_deity_cfg_from_firestore(db, deity_key: str) -> dict:
    """Return merged deity config: Firestore override (if any) on top of
    the hardcoded default. Only fields present in the Firestore doc override.

    onboarding_voice_url and onboarding_version are pass-through-only — they
    exist only in Firestore (written by the regenerate-onboarding endpoint)
    and are not in the hardcoded base."""
    base = dict(_GEMINI_DEITY_CFG.get(deity_key, _GEMINI_DEFAULT_CFG))
    # Pre-seed the gendered default script so callers always see *some*
    # value — Firestore overrides win below if present.
    base["onboarding_script"] = _onboarding_script_default(deity_key)
    try:
        doc = await db.collection(_VOICE_PROFILES_COLLECTION).document(deity_key).get()
        if doc.exists:
            data = doc.to_dict() or {}
            overrides = {k: v for k, v in data.items()
                         if k in ("voice", "tempo", "style", "enabled") and v is not None}
            base.update(overrides)
            # Pass through onboarding fields verbatim. URL/version exist only
            # in Firestore (written by publish-onboarding); script may also
            # come from there to override the hardcoded gendered default.
            for k in ("onboarding_voice_url", "onboarding_version", "onboarding_script"):
                if k in data and data[k] is not None:
                    base[k] = data[k]
    except Exception:  # noqa: BLE001
        pass  # Firestore unavailable — fall back to hardcoded default
    return base


# Per-deity onboarding voice scripts — used by the publish-onboarding endpoint
# when the deity's Firestore doc has no onboarding_script override.
#
# Gendered Hindi verbs are pre-applied per deity:
#   "sun loonga"  for male deities (krishna, shiva, khatoo_shyam, ganesh, bangla_muki_baba)
#   "sun loongi"  for female deities (kali, lakshmi, ambe_maa)
#
# Vocative also matches each deity's chat persona ("Mere priya" for the lord-style
# voices, "Mere pyare bachche" for the parental ones). Admins can override the
# whole string per deity via the admin panel — these are just sensible defaults.
_ONBOARDING_SCRIPT_DEFAULT_MALE = (
    "Mere priya, mujhse boli mein baat karni ho toh yeh button daba dena. "
    "Pause hote hi main tumhari awaaz sun loonga — har din ek baar tumhare liye taiyaar hoon."
)
_ONBOARDING_SCRIPT_DEFAULT_FEMALE = (
    "Mere pyaare bachche, mujhse boli mein baat karni ho toh yeh button daba dena. "
    "Pause hote hi main tumhari awaaz sun loongi — har din ek baar tumhare liye taiyaar hoon."
)
_ONBOARDING_SCRIPT_DEFAULTS: dict[str, str] = {
    "krishna":          _ONBOARDING_SCRIPT_DEFAULT_MALE,
    "shiva":            _ONBOARDING_SCRIPT_DEFAULT_MALE,
    "ganesh":           _ONBOARDING_SCRIPT_DEFAULT_MALE,
    "bangla_muki_baba": _ONBOARDING_SCRIPT_DEFAULT_MALE,
    "khatoo_shyam": (
        "Mere pyare bachche, mujhse boli mein baat karni ho toh yeh button daba dena. "
        "Pause hote hi main tumhari awaaz sun loonga — har din ek baar tumhare liye taiyaar hoon."
    ),
    # Sai calls devotees "beta" / "my child", never "mere priya" — parental
    # vocative like Khatu Shyam, not the lord-style one.
    "sai_baba": (
        "Beta, mujhse boli mein baat karni ho toh yeh button daba dena. "
        "Pause hote hi main teri awaaz sun loonga — main hamesha yahin hoon."
    ),
    "kali":             _ONBOARDING_SCRIPT_DEFAULT_FEMALE,
    "lakshmi":          _ONBOARDING_SCRIPT_DEFAULT_FEMALE,
    "ambe_maa":         _ONBOARDING_SCRIPT_DEFAULT_FEMALE,
}


def _onboarding_script_default(deity_key: str) -> str:
    """Return the gendered default script for a deity, falling back to male."""
    return _ONBOARDING_SCRIPT_DEFAULTS.get(deity_key, _ONBOARDING_SCRIPT_DEFAULT_MALE)


@router.get("/voice-profiles")
async def list_voice_profiles() -> dict:
    """Return all deity voice profiles — hardcoded defaults overlaid with any
    Firestore overrides, plus any custom (Firestore-only) deities.
    Also returns list of valid Gemini voice names."""
    db = get_firestore_client()
    result: dict[str, dict] = {}
    # Built-in deities — expose label+emoji so clients can build dropdowns
    for deity, base_cfg in _GEMINI_DEITY_CFG.items():
        cfg = await _load_deity_cfg_from_firestore(db, deity)
        result[deity] = {
            "voice": cfg.get("voice", "Puck"),
            "tempo": cfg.get("tempo", 1.0),
            "style": cfg.get("style", ""),
            "label": base_cfg.get("label", deity.replace("_", " ").capitalize()),
            "emoji": base_cfg.get("emoji", "✨"),
            "builtin": True,
            "enabled": cfg.get("enabled", True),
            "onboarding_voice_url": cfg.get("onboarding_voice_url"),
            "onboarding_version": cfg.get("onboarding_version"),
            "onboarding_script": cfg.get("onboarding_script"),
        }
    # Default profile
    default_cfg = await _load_deity_cfg_from_firestore(db, "_default")
    result["_default"] = {
        "voice": default_cfg.get("voice", _GEMINI_DEFAULT_CFG["voice"]),
        "tempo": default_cfg.get("tempo", 1.0),
        "style": default_cfg.get("style", _GEMINI_DEFAULT_CFG["style"]),
        "label": "Default (fallback)",
        "emoji": "✨",
        "builtin": True,
        "enabled": True,  # _default is always enabled
    }
    # Custom (Firestore-only) deities — any doc with custom=True
    try:
        docs = await db.collection(_VOICE_PROFILES_COLLECTION).where(filter=FieldFilter("custom", "==", True)).get()
        for doc in docs:
            key = doc.id
            if key in result:
                continue  # already present as built-in
            data = doc.to_dict() or {}
            result[key] = {
                "voice": data.get("voice", _GEMINI_DEFAULT_CFG["voice"]),
                "tempo": data.get("tempo", 1.0),
                "style": data.get("style", _GEMINI_DEFAULT_CFG["style"]),
                "label": data.get("label", key.capitalize()),
                "emoji": data.get("emoji", "✨"),
                "builtin": False,
                "enabled": data.get("enabled", True),
                "onboarding_voice_url": data.get("onboarding_voice_url"),
                "onboarding_version": data.get("onboarding_version"),
                "onboarding_script": data.get("onboarding_script") or _onboarding_script_default(key),
            }
    except Exception:  # noqa: BLE001
        pass
    return {"deities": result, "valid_voices": _GEMINI_VALID_VOICES}


class VoiceProfileUpdate(BaseModel):
    voice: Optional[str] = None
    tempo: Optional[float] = None
    style: Optional[str] = None
    enabled: Optional[bool] = None
    # Per-deity onboarding voice script — what gets TTS-rendered when admin
    # clicks Publish. None leaves the existing value untouched; empty string
    # is treated as "reset to default" by save_voice_profile.
    onboarding_script: Optional[str] = None


class VoiceProfileCreate(BaseModel):
    key: str           # e.g. "saraswati" — lowercase slug, no spaces
    label: str         # display name e.g. "Saraswati"
    emoji: str = "✨"
    voice: str = "Puck"
    tempo: float = 1.25
    style: str = ""


@router.post("/voice-profiles")
async def create_voice_profile(req: VoiceProfileCreate) -> dict:
    """Create a new custom deity voice profile stored only in Firestore."""
    import re as _re  # noqa: PLC0415
    key = _re.sub(r"[^a-z0-9_]", "", req.key.lower().strip())
    if not key:
        raise HTTPException(status_code=400, detail="key must be a non-empty lowercase slug")
    if key in _BUILTIN_DEITY_KEYS:
        raise HTTPException(status_code=400, detail=f"{key!r} is a built-in deity — use PATCH to edit it")
    if req.voice not in _GEMINI_VALID_VOICES:
        raise HTTPException(status_code=400, detail=f"Invalid voice {req.voice!r}")
    if not (0.25 <= req.tempo <= 3.0):
        raise HTTPException(status_code=400, detail="tempo must be between 0.25 and 3.0")
    db = get_firestore_client()
    await db.collection(_VOICE_PROFILES_COLLECTION).document(key).set({
        "custom": True,
        "label": req.label,
        "emoji": req.emoji,
        "voice": req.voice,
        "tempo": req.tempo,
        "style": req.style,
    })
    return {"deity": key, "label": req.label, "emoji": req.emoji,
            "voice": req.voice, "tempo": req.tempo, "style": req.style, "builtin": False}


@router.post("/voice-profiles/{deity}")
async def save_voice_profile(deity: str, req: VoiceProfileUpdate) -> dict:
    """Save a per-deity voice profile override to Firestore.
    Works for both built-in and custom deities."""
    deity_key = _GOD_ALIASES_GLOBAL.get(deity.lower().strip(), deity.lower().strip())
    if req.voice and req.voice not in _GEMINI_VALID_VOICES:
        raise HTTPException(status_code=400, detail=f"Invalid voice {req.voice!r}. Valid: {_GEMINI_VALID_VOICES}")
    if req.tempo is not None and not (0.25 <= req.tempo <= 3.0):
        raise HTTPException(status_code=400, detail="tempo must be between 0.25 and 3.0")

    db = get_firestore_client()
    # Verify deity exists (either built-in or already in Firestore)
    if deity_key not in _BUILTIN_DEITY_KEYS:
        doc = await db.collection(_VOICE_PROFILES_COLLECTION).document(deity_key).get()
        if not doc.exists:
            raise HTTPException(status_code=404, detail=f"Unknown deity: {deity_key!r}")

    patch: dict = {}
    if req.voice is not None:
        patch["voice"] = req.voice
    if req.tempo is not None:
        patch["tempo"] = req.tempo
    if req.style is not None:
        patch["style"] = req.style
    if req.enabled is not None:
        patch["enabled"] = req.enabled
    if req.onboarding_script is not None:
        # Empty string → clear override so the gendered default takes over again.
        # Otherwise keep what the admin typed, capped at 1 KB to stop runaway input.
        stripped = req.onboarding_script.strip()
        if not stripped:
            from google.cloud.firestore_v1 import DELETE_FIELD  # noqa: PLC0415
            patch["onboarding_script"] = DELETE_FIELD
        else:
            if len(stripped) > 1024:
                raise HTTPException(status_code=400, detail="onboarding_script must be ≤ 1024 chars")
            patch["onboarding_script"] = stripped
    if not patch:
        raise HTTPException(status_code=400, detail="Nothing to update")

    await db.collection(_VOICE_PROFILES_COLLECTION).document(deity_key).set(patch, merge=True)
    cfg = await _load_deity_cfg_from_firestore(db, deity_key)
    return {
        "deity": deity_key,
        "voice": cfg.get("voice"),
        "tempo": cfg.get("tempo"),
        "style": cfg.get("style"),
        "onboarding_script": cfg.get("onboarding_script"),
    }


@router.delete("/voice-profiles/{deity}")
async def delete_voice_profile(deity: str) -> dict:
    """Built-in deity: deletes Firestore override → reverts to hardcoded defaults.
    Custom deity: fully removes the Firestore document."""
    deity_key = _GOD_ALIASES_GLOBAL.get(deity.lower().strip(), deity.lower().strip())
    db = get_firestore_client()
    if deity_key in _BUILTIN_DEITY_KEYS:
        # Reset — just wipe overrides, keep the profile
        await db.collection(_VOICE_PROFILES_COLLECTION).document(deity_key).delete()
        base = dict(_GEMINI_DEITY_CFG.get(deity_key, _GEMINI_DEFAULT_CFG))
        return {"deity": deity_key, "deleted": False,
                "voice": base.get("voice"), "tempo": base.get("tempo"), "style": base.get("style")}
    # Custom deity — permanently delete
    doc = await db.collection(_VOICE_PROFILES_COLLECTION).document(deity_key).get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail=f"Deity {deity_key!r} not found")
    await db.collection(_VOICE_PROFILES_COLLECTION).document(deity_key).delete()
    return {"deity": deity_key, "deleted": True}


@router.post("/voice-profiles/{deity}/publish-onboarding")
async def publish_onboarding_clip(deity: str) -> dict:
    """Render the deity's *saved* onboarding voice script with its voice profile,
    upload as WAV to the deity-media bucket, and persist URL+version to
    voice_profiles/{deity}.

    Source of the script: the `onboarding_script` field on the deity's
    Firestore doc. Falls back to the gendered per-deity default in
    _ONBOARDING_SCRIPT_DEFAULTS when no override is saved.

    Workflow expected from the admin panel:
      1. Edit textarea → click "Save Changes" (persists script to Firestore).
      2. Click "Test" → calls /tts with current textarea content (no upload,
         used for trial-and-error without overwriting prod).
      3. Click "Publish" → this endpoint reads the SAVED script and writes
         the rendered clip to GCS + Firestore, where production picks it up
         via the server-proxied /api/gods/onboarding-clips route.

    Zero TTS API calls happen during the actual tutorial — the user app
    plays the pre-rendered MP3 directly from the public deity-media bucket,
    so daily voice credits are never decremented.

    Output is encoded as 64 kbps mono MP3 (lameenc) so the file stays under
    ~120 KB for a 14s clip — uncompressed WAV at the same length is ~670 KB.
    """
    import time as _time  # noqa: PLC0415

    deity_key = _GOD_ALIASES_GLOBAL.get(deity.lower().strip(), deity.lower().strip())
    db = get_firestore_client()

    # Verify deity exists in either the hardcoded set or Firestore.
    if deity_key not in _BUILTIN_DEITY_KEYS:
        doc = await db.collection(_VOICE_PROFILES_COLLECTION).document(deity_key).get()
        if not doc.exists:
            raise HTTPException(status_code=404, detail=f"Unknown deity: {deity_key!r}")

    deity_cfg = await _load_deity_cfg_from_firestore(db, deity_key)
    style_instruction = deity_cfg.get("style", "")
    # Script: saved override → gendered default. Never empty by construction
    # (deity_cfg always seeds the default first), but guard anyway.
    script = (deity_cfg.get("onboarding_script") or _onboarding_script_default(deity_key)).strip()
    if not script:
        raise HTTPException(status_code=400, detail="No onboarding script available for this deity")

    # Wrap meta-directives in voice_instructions tags so Gemini treats them as
    # stage directions, not text to read aloud (same pattern as /tts above).
    tts_contents = (
        f"<voice_instructions>\n{style_instruction}\n</voice_instructions>\n\n{script}"
    ) if style_instruction else script

    from google import genai          # noqa: PLC0415
    from google.genai import types as _gtypes  # noqa: PLC0415
    from app.config import get_settings  # noqa: PLC0415

    _settings = get_settings()
    _gai = genai.Client(
        vertexai=True,
        project=_settings.google_cloud_project,
        location="us-central1",
    )

    # Collect the full PCM stream to bytes — for a 5–8s clip this is well under
    # 500 KB so single-shot collection is fine (no need to stream to GCS).
    loop = asyncio.get_event_loop()

    def _generate_pcm() -> bytes:
        chunks: list[bytes] = []
        try:
            for _chunk in _gai.models.generate_content_stream(
                model="gemini-2.5-flash-preview-tts",
                contents=tts_contents,
                config=_gtypes.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=_gtypes.SpeechConfig(
                        voice_config=_gtypes.VoiceConfig(
                            prebuilt_voice_config=_gtypes.PrebuiltVoiceConfig(
                                voice_name=deity_cfg.get("voice", "Puck"),
                            )
                        )
                    ),
                ),
            ):
                try:
                    _pcm = _chunk.candidates[0].content.parts[0].inline_data.data
                    if _pcm:
                        chunks.append(_pcm)
                except (IndexError, AttributeError):
                    pass
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(str(exc)) from exc
        return b"".join(chunks)

    try:
        pcm = await loop.run_in_executor(None, _generate_pcm)
    except RuntimeError as exc:
        logger.warning("onboarding_tts_failed", deity=deity_key, error=str(exc))
        raise HTTPException(status_code=503, detail=f"TTS generation failed: {exc}") from exc

    if not pcm:
        raise HTTPException(status_code=503, detail="TTS returned no audio data")

    # Encode the raw PCM (24kHz 16-bit mono) to MP3 at 64 kbps mono.
    # 64 kbps voice is indistinguishable from the source for spoken content
    # and lands a 14s clip around ~110 KB vs ~670 KB for uncompressed WAV.
    # lameenc ships pre-built wheels (no ffmpeg dependency on the runtime).
    import lameenc  # noqa: PLC0415

    def _pcm_to_mp3(pcm_bytes: bytes) -> bytes:
        encoder = lameenc.Encoder()
        encoder.set_bit_rate(64)
        encoder.set_in_sample_rate(24000)
        encoder.set_channels(1)
        encoder.set_quality(2)  # 0=best/slowest, 9=worst/fastest. 2 is the sweet spot.
        mp3 = encoder.encode(pcm_bytes)
        mp3 += encoder.flush()
        return mp3

    mp3_bytes = await loop.run_in_executor(None, _pcm_to_mp3, pcm)

    # Upload to the existing deity-media bucket under onboarding/ so the same
    # public-read IAM that already powers deity images/music applies here too.
    bucket = _require_bucket()
    object_name = f"onboarding/{deity_key}.mp3"
    project = _settings.google_cloud_project
    url = await _dms.upload_file(project, bucket, object_name, mp3_bytes, "audio/mpeg")

    # Bump version (unix ms) so frontends can cache-bust when content changes.
    version = int(_time.time() * 1000)
    await db.collection(_VOICE_PROFILES_COLLECTION).document(deity_key).set(
        {
            "onboarding_voice_url": url,
            "onboarding_version": version,
        },
        merge=True,
    )

    logger.info(
        "onboarding_clip_published",
        deity=deity_key,
        pcm_bytes=len(pcm),
        mp3_bytes=len(mp3_bytes),
        version=version,
        script_len=len(script),
    )
    return {
        "deity": deity_key,
        "onboarding_voice_url": url,
        "onboarding_version": version,
        "size_kb": round(len(mp3_bytes) / 1024, 1),
    }


# ── end Voice-profile management ─────────────────────────────────────────────

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# DEITY MEDIA — per-deity background image (→ WebP) and background music
# Files are stored in GCS (env: GCS_DEITY_MEDIA_BUCKET) under deity_media/.
# Public GCS URLs are persisted to Firestore `deity_media/{deity}` so the
# Android app and any other client can fetch them reliably via the API without
# depending on the ephemeral container filesystem.
#
# GCS object naming:
#   deity_media/{deity}.webp          ← background image (always converted to WebP)
#   deity_media/{deity}_music.{ext}   ← background music (mp3 / ogg / wav / aac / m4a)
#
# Admin endpoints (require auth):
#   POST   /admin/api/deity-media/{deity}/image   — upload image
#   POST   /admin/api/deity-media/{deity}/music   — upload music
#   DELETE /admin/api/deity-media/{deity}/{type}  — remove image or music
#
# Public read endpoints (no auth required, used by Android):
#   GET    /admin/api/deity-media                 — list all deities
#   GET    /admin/api/deity-media/{deity}         — single deity record
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

from app.services import deity_media_service as _dms  # noqa: E402

_ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif"}
_ALLOWED_AUDIO_EXTS = {".mp3", ".ogg", ".wav", ".aac", ".m4a"}


def _require_bucket() -> str:
    """Return configured GCS bucket name or raise 503."""
    from app.config import get_settings  # noqa: PLC0415
    bucket = get_settings().gcs_deity_media_bucket
    if not bucket:
        raise HTTPException(
            status_code=503,
            detail="GCS_DEITY_MEDIA_BUCKET is not configured on this server.",
        )
    return bucket


@router.get("/deity-media")
async def list_deity_media() -> dict:
    """Return a map of deity → {image_url, music_url, …} for all deities.

    Reads from Firestore `deity_media` collection. Safe to call from the Android
    app — no write permission required, no GCS dependency at read time.
    """
    db = get_firestore_client()
    media = await _dms.list_all_media(db)
    return {"media": media}


@router.get("/deity-media/{deity}")
async def get_deity_media(deity: str) -> dict:
    """Return media record for a single deity. 404 if no media uploaded yet."""
    deity_key = deity.lower().strip().replace("-", "_")
    db = get_firestore_client()
    record = await _dms.get_media_record(db, deity_key)
    if not record:
        raise HTTPException(status_code=404, detail=f"No media found for deity '{deity_key}'")
    return {"deity": deity_key, **record}


@router.post("/deity-media/{deity}/image")
async def upload_deity_image(deity: str, file: UploadFile = File(...)) -> dict:
    """Upload a deity background image. Converts any format to WebP (max 1920 px wide).

    Stores the file in GCS and saves the public URL to Firestore.
    """
    import io  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415

    deity_key = deity.lower().strip().replace("-", "_")
    content_type = (file.content_type or "").split(";")[0].strip()
    filename = (file.filename or "").lower()
    if content_type not in _ALLOWED_IMAGE_TYPES and not filename.endswith(
        (".jpg", ".jpeg", ".png", ".webp", ".gif")
    ):
        raise HTTPException(status_code=400, detail=f"Unsupported image type: {content_type}")

    data = await file.read()
    try:
        img = Image.open(io.BytesIO(data)).convert("RGBA")
        if img.width > 1920:
            ratio = 1920 / img.width
            img = img.resize((1920, int(img.height * ratio)), Image.LANCZOS)
        bg = Image.new("RGBA", img.size, (0, 0, 0, 255))
        bg.paste(img, mask=img.split()[3] if img.mode == "RGBA" else None)
        buf = io.BytesIO()
        bg.convert("RGB").save(buf, format="WEBP", quality=85, method=6)
        webp_bytes = buf.getvalue()
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Image processing failed: {exc}") from exc

    bucket = _require_bucket()
    object_name = f"deity_media/{deity_key}.webp"
    from app.config import get_settings  # noqa: PLC0415
    project = get_settings().google_cloud_project
    url = await _dms.upload_file(project, bucket, object_name, webp_bytes, "image/webp")

    db = get_firestore_client()
    size_kb = round(len(webp_bytes) / 1024, 1)
    await _dms.save_media_url(db, deity_key, "image_url", url, size_kb)

    return {"deity": deity_key, "image_url": url, "size_kb": size_kb}


@router.post("/deity-media/{deity}/music")
async def upload_deity_music(deity: str, file: UploadFile = File(...)) -> dict:
    """Upload a deity background music file (MP3/OGG/WAV/AAC/M4A). Stored as-is in GCS."""
    deity_key = deity.lower().strip().replace("-", "_")
    filename = file.filename or "track.mp3"
    ext = pathlib.Path(filename).suffix.lower() or ".mp3"
    if ext not in _ALLOWED_AUDIO_EXTS:
        raise HTTPException(status_code=400, detail=f"Unsupported audio format: {ext}")

    data = await file.read()
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Music file too large (max 20 MB)")

    _AUDIO_CONTENT_TYPES = {
        ".mp3": "audio/mpeg",
        ".ogg": "audio/ogg",
        ".wav": "audio/wav",
        ".aac": "audio/aac",
        ".m4a": "audio/mp4",
    }
    content_type = _AUDIO_CONTENT_TYPES.get(ext, "audio/mpeg")

    bucket = _require_bucket()
    object_name = f"deity_media/{deity_key}_music{ext}"
    from app.config import get_settings  # noqa: PLC0415
    project = get_settings().google_cloud_project
    url = await _dms.upload_file(project, bucket, object_name, data, content_type)

    db = get_firestore_client()
    size_kb = round(len(data) / 1024, 1)
    await _dms.save_media_url(db, deity_key, "music_url", url, size_kb)

    return {"deity": deity_key, "music_url": url, "size_kb": size_kb}


@router.delete("/deity-media/{deity}/{media_type}")
async def delete_deity_media(deity: str, media_type: str) -> dict:
    """Delete deity image or music from GCS and remove the URL from Firestore.

    media_type must be 'image' or 'music'.
    """
    deity_key = deity.lower().strip().replace("-", "_")
    bucket = _require_bucket()
    from app.config import get_settings  # noqa: PLC0415
    project = get_settings().google_cloud_project
    db = get_firestore_client()

    if media_type == "image":
        object_name = f"deity_media/{deity_key}.webp"
        existed = await _dms.delete_file(project, bucket, object_name)
        if not existed:
            raise HTTPException(status_code=404, detail="No image found in GCS")
        await _dms.delete_media_field(db, deity_key, "image_url")
        return {"deity": deity_key, "deleted": "image"}

    elif media_type == "music":
        # Try all supported audio extensions
        deleted_ext: str | None = None
        for ext in _ALLOWED_AUDIO_EXTS:
            if await _dms.delete_file(project, bucket, f"deity_media/{deity_key}_music{ext}"):
                deleted_ext = ext
                break
        if not deleted_ext:
            raise HTTPException(status_code=404, detail="No music found in GCS")
        await _dms.delete_media_field(db, deity_key, "music_url")
        return {"deity": deity_key, "deleted": "music"}

    else:
        raise HTTPException(status_code=400, detail="media_type must be 'image' or 'music'")


# ── end Deity media ───────────────────────────────────────────────────────────



class TTSRequest(BaseModel):
    text: str
    language: str = "en"
    god: Optional[str] = None
    tempo: float = 1.0   # 0.5 = very slow, 1.0 = normal, 2.0 = very fast


@router.post("/tts")
async def text_to_speech(req: TTSRequest) -> Response:
    """Synthesise speech via Gemini 2.5 Flash TTS with per-deity voice styling.

    Uses generate_content_stream so the browser can start playing audio while
    Gemini is still generating — dramatically cuts perceived latency.
    Returns a streaming WAV response (24 kHz 16-bit mono).
    """
    import struct  # noqa: PLC0415

    # ── 1. Clean text ──────────────────────────────────────────────────────
    # Rules (in order):
    #   a) Skip lines that are predominantly Devanagari — TTS mangles Sanskrit
    #      shloka in original script; the Roman transliteration is spoken instead.
    #   b) Skip attribution lines: "— Bhagavad Gita 3.35" style.
    #   c) Strip blockquote markers (>) but keep the prose/transliteration text.
    _devanagari_re = re.compile(r"[\u0900-\u097F]")
    _attrib_re     = re.compile(r"^\s*[\u2014\u2013\-]\s*")

    def _keep_line(ln: str) -> bool:
        stripped = ln.lstrip("> ").strip()
        if not stripped:
            return False
        deva_chars = len(_devanagari_re.findall(stripped))
        alpha_chars = sum(c.isalpha() for c in stripped)
        if alpha_chars > 0 and deva_chars / alpha_chars >= 0.5:
            return False  # mostly Devanagari — skip
        if _attrib_re.match(stripped):
            return False  # attribution line — skip
        return True

    lines = req.text.splitlines()
    prose = "\n".join(re.sub(r"^>\s*", "", ln) for ln in lines if _keep_line(ln))
    clean = re.sub(r"\*\*(.+?)\*\*", r"\1", prose)
    clean = re.sub(r"[*_`#\[\]]", "", clean)
    clean = re.sub(r"\n+", " ", clean).strip()

    # Limit to first ~600 chars at a sentence boundary.
    # The LLM prompt already caps at 100 words (~500 chars); this is a safety
    # ceiling in case of longer responses, not a deliberate truncation.
    if len(clean) > 600:
        seg = clean[:630]
        last_end = max(seg.rfind("."), seg.rfind("!"), seg.rfind("?"), seg.rfind("।"))
        clean = clean[:last_end + 1].strip() if last_end > 80 else clean[:600].strip()

    if not clean:
        raise HTTPException(status_code=400, detail="text is empty after cleaning")

    deity_key = (req.god or "").strip().lower()
    # Normalise alternate spellings
    deity_key = _GOD_ALIASES_GLOBAL.get(deity_key, deity_key)
    db_tts = get_firestore_client()
    deity_cfg = await _load_deity_cfg_from_firestore(db_tts, deity_key)

    style_instruction = deity_cfg["style"]
    _req_lang = req.language if req.language != "hi-en" else "hi"
    if req.language == "hi-en":
        # Hinglish: keep one consistent warm Indian accent throughout.
        # Explicitly forbid accent-switching on English words.
        style_instruction += (
            " The text is Hinglish — a natural mix of Hindi and English."
            " Speak with a single consistent warm Indian accent for the ENTIRE response."
            " Do NOT switch to a Western or American accent when English words or phrases appear."
            " All English words must be pronounced with the same Indian English accent."
            " Maintain one unified, seamless vocal tone from start to finish."
        )
    elif _req_lang in ("hi", "sa"):
        style_instruction += " Speak in the language of the text."

    # Tempo: use deity default unless caller explicitly overrides.
    # Put the speed directive FIRST so it is the dominant instruction.
    _base_tempo = deity_cfg.get("tempo", 1.0)
    _tempo = _base_tempo if req.tempo == 1.0 else req.tempo
    _tempo = max(0.25, min(_tempo, 3.0))
    if _tempo <= 0.6:
        _speed_dir = "SPEAKING RATE: extremely slow. Long deliberate pauses after every phrase."
    elif _tempo <= 0.85:
        _speed_dir = "SPEAKING RATE: slow and calm. Gentle pauses between sentences."
    elif _tempo <= 1.15:
        _speed_dir = ""  # normal — no override needed
    elif _tempo <= 1.5:
        _speed_dir = "SPEAKING RATE: slightly faster than normal. Brisk but warm."
    elif _tempo <= 2.0:
        _speed_dir = "SPEAKING RATE: fast. Energetic delivery, keep clarity."
    else:
        _speed_dir = "SPEAKING RATE: very fast. Rapid but articulate."

    if _speed_dir:
        styled_text = f"{_speed_dir}\n\n{style_instruction}"
    else:
        styled_text = style_instruction.strip()

    # ── 2. Stream PCM from Gemini TTS ──────────────────────────────────────
    # Gemini TTS (gemini-2.5-flash-preview-tts) does NOT support
    # system_instruction — passing it causes 400 INVALID_ARGUMENT.
    # Style / voice-acting instructions must be in `contents`, but if placed
    # as raw text the model reads them aloud.
    # Solution: wrap in <voice_instructions> XML tags. The model treats tagged
    # meta-directives as stage directions and speaks only the text after them.
    if styled_text:
        tts_contents = (
            f"<voice_instructions>\n{styled_text}\n</voice_instructions>\n\n{clean}"
        )
    else:
        tts_contents = clean

    # Pull the first PCM chunk before creating StreamingResponse so we can
    # return a real 503 if the voice name / API call is invalid. The try/except
    # around StreamingResponse() won't catch generator-internal exceptions.
    from google import genai          # noqa: PLC0415
    from google.genai import types as _gtypes  # noqa: PLC0415
    from app.config import get_settings  # noqa: PLC0415
    import queue as _queue  # noqa: PLC0415
    import threading  # noqa: PLC0415
    import audioop as _audioop  # noqa: PLC0415

    _settings = get_settings()
    _gai = genai.Client(vertexai=True, project=_settings.google_cloud_project, location="us-central1")

    _q: _queue.Queue = _queue.Queue()
    _DONE = object()

    def _producer():
        try:
            for _chunk in _gai.models.generate_content_stream(
                model="gemini-2.5-flash-preview-tts",
                contents=tts_contents,
                config=_gtypes.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=_gtypes.SpeechConfig(
                        voice_config=_gtypes.VoiceConfig(
                            prebuilt_voice_config=_gtypes.PrebuiltVoiceConfig(
                                voice_name=deity_cfg["voice"],
                            )
                        )
                    ),
                ),
            ):
                try:
                    _pcm = _chunk.candidates[0].content.parts[0].inline_data.data
                    if _pcm:
                        _q.put(_pcm)
                except (IndexError, AttributeError):
                    pass
        except Exception as _exc:
            _q.put(_exc)
        finally:
            _q.put(_DONE)

    threading.Thread(target=_producer, daemon=True).start()
    _loop = asyncio.get_event_loop()

    # Eagerly wait for first item — before any response headers are sent.
    _first = await _loop.run_in_executor(None, _q.get)
    if isinstance(_first, Exception):
        logger.warning("gemini_tts_failed", voice=deity_cfg["voice"], error=str(_first), deity=deity_key)
        raise HTTPException(status_code=503, detail="TTS unavailable, use browser fallback")
    if _first is _DONE:
        raise HTTPException(status_code=503, detail="TTS returned no audio")

    def _wav_header(data_size: int = 0x7FFFFFFF) -> bytes:
        _sr, _ch, _bps = 24000, 1, 16
        _br = _sr * _ch * _bps // 8
        return struct.pack("<4sI4s4sIHHIIHH4sI",
            b"RIFF", 36 + data_size, b"WAVE",
            b"fmt ", 16, 1, _ch, _sr, _br, _ch * _bps // 8, _bps,
            b"data", data_size)

    # PCM time-stretch: compress sample count so browser plays faster at 24 kHz.
    # audioop.ratecv converts inrate→outrate; outrate = 24000/_tempo gives _tempo× speedup.
    _pcm_inrate = 24000
    _pcm_outrate = max(8000, min(48000, int(24000 / _tempo)))
    _rs_state: list = [None]  # mutable container for audioop per-chunk state

    def _resample(chunk: bytes) -> bytes:
        if _pcm_outrate == _pcm_inrate:
            return chunk
        out, _rs_state[0] = _audioop.ratecv(chunk, 2, 1, _pcm_inrate, _pcm_outrate, _rs_state[0])
        return out

    async def _stream_remaining() -> AsyncGenerator[bytes, None]:
        yield _wav_header()
        yield _resample(_first)
        while True:
            _item = await _loop.run_in_executor(None, _q.get)
            if _item is _DONE:
                break
            if isinstance(_item, Exception):
                logger.warning("gemini_tts_stream_error", error=str(_item), deity=deity_key)
                break
            yield _resample(_item)

    return StreamingResponse(
        _stream_remaining(),
        media_type="audio/wav",
        headers={"Cache-Control": "no-store"},
    )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# PROMPT TEST — live SSE stream using real retrieval + Gemini
# Must be declared before /profiles/{profile_id} so FastAPI matches the
# literal path segment "test" before treating it as a profile_id parameter.
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class ProfileTestRequest(BaseModel):
    query: str
    language: str = "en"
    session_id: Optional[str] = None   # enables multi-turn history in the preview chat
    preview_user: Optional[str] = None  # the panel's test user: the same one across chats is a returning person
    god: Optional[str] = None         # narrow retrieval to a specific deity
    profile_id: Optional[str] = None    # the profile being previewed — picks its conversation flow (v14 = mood flow)
    system_prompt_override: Optional[str] = None
    augmented_query_template_override: Optional[str] = None
    greeting_template_override: Optional[str] = None
    voice_mode: bool = False           # when True, prepend a spoken-word instruction so
                                       # Gemini replies in 2-3 short conversational sentences
                                       # with no markdown — suitable for TTS read-back
    model: Optional[str] = None        # panel-only TEST model: registry id, raw OpenRouter
                                       # slug, or "auto". Forces this model for THIS preview
                                       # call only — never affects production / real users.
    show_verse_numbers: bool = False   # TEST-ONLY: keep chapter.verse numbers on citations in
                                       # the preview (production always strips them — they are
                                       # unreliable until the verse-index rebuild, issue #14).
    verse_from_knowledge: bool = False # TEST-ONLY: ask the model to supply the canonical verse
                                       # number from its own training instead of the chunk's.
    web_search: bool = False           # TEST-ONLY: enable OpenRouter web search (":online") so the
                                       # model can verify the verse number; needs an OpenRouter model.


@router.post("/profiles/test")
async def test_profile_prompt(req: ProfileTestRequest) -> StreamingResponse:
    """Stream a real Gemini response for a test query.

    If *_override fields are provided, those prompts are used directly so
    admins can test unsaved draft changes without saving first.
    If only profile_id is given, the saved profile is loaded from Firestore.
    If session_id is provided, conversation history is loaded and saved so
    the preview chat retains context across turns.
    Returns text/event-stream with JSON event lines:
      data: {"type": "token",   "content": "..."}   (many)
      data: {"type": "sources", "count": N}          (once)
      data: {"type": "done"}                          (once)
      data: {"type": "error",   "message": "..."}    (on failure)
    """
    from app.dependencies import (  # noqa: PLC0415
        get_chat_history_service,
        get_llm_service,
        get_retrieval_service,
    )

    llm_svc = get_llm_service()
    history_svc = get_chat_history_service() if req.session_id else None

    # V24 preview (Aryaman 2026-10-27): the astro steps (birth check, chart lines) only run for a
    # known user. Each preview chat is its own test user, so every new preview chat starts like an
    # old user with no saved birth details. Other profiles get no uid, exactly as before.
    preview_uid: str | None = None
    preview_name = ""
    preview_base = ""
    if req.session_id:
        from app.services.llm import _V24_PROFILES, _load_active_profile  # noqa: PLC0415
        try:
            preview_base = (req.profile_id or (await _load_active_profile())["id"]).split("+")[0]
        except Exception:  # noqa: BLE001
            preview_base = ""
        if preview_base in _V24_PROFILES or await llm_svc.return_chat_on(preview_base, "test"):
            # The panel's "New visit" keeps preview_user and changes session_id, so memory and the return
            # chat can be tried in the panel. Always under the panel-preview- prefix, never a real user.
            test_user = req.preview_user if re.fullmatch(r"[A-Za-z0-9-]{1,64}", req.preview_user or "") else req.session_id
            preview_uid = f"panel-preview-{test_user}"
            preview_name = "Raju"

    # When voice_mode is active, prepend a spoken-word instruction to the
    # system prompt so Gemini replies conversationally without markdown.
    # If the admin has provided their own system_prompt_override, the voice
    # prefix is prepended to it so deity / persona context is preserved.
    _VOICE_PREFIX = (
        "VOICE MODE: You are speaking aloud, not writing. "
        "Reply in exactly 2-3 short, warm, conversational sentences. "
        "Do NOT use markdown, bullet points, asterisks, headers, or numbered lists. "
        "Speak naturally as if having a conversation. "
        "End with one brief, natural follow-up question in the same language.\n\n"
    )
    effective_system_override: Optional[str] = req.system_prompt_override
    if req.voice_mode:
        effective_system_override = (
            _VOICE_PREFIX + req.system_prompt_override
            if req.system_prompt_override
            else _VOICE_PREFIX
        )

    # TEST-ONLY verse-identification modes (issue #14). The chunk's own verse
    # number is unreliable, so let the model supply the canonical chapter.verse
    # instead — from its own training and/or by web search. Appended to the edited
    # system prompt (the preview always sends one); production never sees this.
    _verse_instr = ""
    if req.verse_from_knowledge:
        _verse_instr += (
            "\n\nVERSE IDENTIFICATION (TEST MODE): For any scripture verse you quote, identify its "
            "correct canonical chapter and verse number from your OWN knowledge of the scripture "
            "(e.g. 'Bhagavad Gita 2.47'), even if the provided context omits the number or gives a "
            "wrong one. If you are not confident of the exact number, say so rather than inventing one.\n"
        )
    if req.web_search:
        _verse_instr += (
            "\n\nWEB VERSE LOOKUP (TEST MODE): You have web search available. Use it to verify the correct "
            "canonical chapter and verse number for any scripture you quote, then state that number. "
            "Prefer authoritative sources.\n"
        )
    if _verse_instr and effective_system_override:
        effective_system_override = effective_system_override + _verse_instr

    async def _stream() -> AsyncGenerator[str, None]:
        # Load history for multi-turn context
        history = await history_svc.get_history(req.session_id) if history_svc else []

        # Detect Romanized Hindi (Latin-script Hindi) — langdetect is completely
        # unreliable for it (returns "id", "fi", "so" etc.).  We use a word-list
        # of short, unambiguous Hindi function words that never appear in English.
        # Also detect native-script queries via Unicode block ranges.
        effective_language = req.language
        query_lower = req.query.lower()
        query_words = set(query_lower.split())

        def _detect_script_language(text: str) -> str | None:
            """Return language code if the text contains a recognisable non-Latin script."""
            for ch in text:
                cp = ord(ch)
                if 0x0900 <= cp <= 0x097F:  # Devanagari → Hindi / Sanskrit / Marathi
                    return "hi"
                if 0x0C00 <= cp <= 0x0C7F:  # Telugu
                    return "te"
                if 0x0B80 <= cp <= 0x0BFF:  # Tamil
                    return "ta"
                if 0x0980 <= cp <= 0x09FF:  # Bengali
                    return "bn"
            return None

        detected = _detect_script_language(req.query)
        if detected:
            effective_language = detected
        elif query_words & _HINDI_ROMAN_WORDS_TTS:
            # Latin-script query with Hindi words = Hinglish — use hi-en so the
            # LLM mirrors the mix rather than forcing pure Hindi or pure English.
            latin_only_words = query_words - _HINDI_ROMAN_WORDS_TTS
            effective_language = "hi-en" if latin_only_words else "hi"
        else:
            # Word list missed this query (e.g. "Adhyatmik yatra kya?" — valid Hindi
            # vocabulary words not in the function-word list).
            # Fall back to the session's established language from recent history
            # so the conversation doesn't randomly switch to English mid-session.
            if history:
                recent_langs = []
                for msg in history[-4:]:  # look at last 2 turns (4 messages)
                    content = msg.get("content", "")
                    sl = _detect_script_language(content)
                    if sl:
                        recent_langs.append(sl)
                    elif set(content.lower().split()) & _HINDI_ROMAN_WORDS_TTS:
                        recent_langs.append("hi-en")
                if recent_langs:
                    # Use most common recent language rather than defaulting to "en"
                    from collections import Counter  # noqa: PLC0415
                    effective_language = Counter(recent_langs).most_common(1)[0][0]

        god = (req.god or "").strip().lower() or None

        # RAG MODE: fetch top-k scripture chunks for this deity so the Live
        # Preview exercises the SAME retrieval the production /ws/chat path does.
        # Failure-safe: any retrieval error (missing vector index, no corpus for
        # this deity) falls back to chunks=[] — i.e. LLM-direct — so the preview
        # never breaks. The sources frame then reports the real chunk count, which
        # is what tells you whether retrieval actually returned anything.
        chunks: list = []
        v20_plan = None
        # The return chat runs here as it does on /ws/chat, on this preview chat's own test user, so
        # it can be tried with the real model (the test switch) before it is switched on for users.
        from app.services import chat_flow, devotee_issues, return_flow  # noqa: PLC0415
        return_preview = bool(preview_uid and god and await llm_svc.return_chat_on(preview_base, "test"))
        ret = None
        if return_preview:
            ret = await return_flow.plan_turn(get_firestore_client(), preview_uid, god, req.session_id,
                                              history, req.query, llm_svc.read_issue_message)
        try:
            if await chat_settings_service.resolve_rag_enabled(get_firestore_client(), scope="test"):
                from app.services.retrieval import build_contextual_query  # noqa: PLC0415
                # V20 preview: plan the turn (problem card) as the live /ws/chat path does.
                try:
                    v20_plan = await llm_svc.plan_v20_turn(
                        req.query, history, uid=preview_uid, flow_profile_id=req.profile_id or None,
                        **({"return_plan": ret} if ret else {}))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("prompt_test_v20_plan_failed", error=str(exc))
                # Same skip rule as live /ws/chat: preview must retrieve exactly when live does.
                skip_reason = llm_svc.retrieval_skip_reason(req.query, history, v20_plan)
                if skip_reason:
                    logger.info("prompt_test_retrieval_skipped_v23_not_verse", god=god,
                                stage=skip_reason)
                else:
                    ret_verse = bool(ret and ret.get("mode") == "return"
                                     and chat_flow.base_stage(ret.get("stage")) == chat_flow.C_VERSE)
                    retrieval_query = (return_flow.verse_query(ret.get("summary"), req.query) if ret_verse
                                       else build_contextual_query(req.query, history))
                    chunks = await get_retrieval_service().retrieve(retrieval_query, god=god)
                    if ret_verse:
                        chunks, _reused = return_flow.pick_verse(chunks, ret["issue"])
                    logger.info("prompt_test_retrieval_done", god=god, chunks=len(chunks))
            else:
                logger.info("prompt_test_retrieval_skipped_rag_disabled", god=god)
        except Exception as exc:  # noqa: BLE001
            logger.warning("prompt_test_retrieval_failed_llm_direct", god=god, error=str(exc))
            chunks = []

        yield f"data: {_json.dumps({'type': 'sources', 'count': len(chunks)})}\n\n"

        # Resolve the panel-only TEST model (registry id → slug, or raw slug).
        # Passed as a per-call override with production routing disabled, so the
        # preview is fully isolated: it neither reads nor changes the live model.
        test_model_override = None
        if req.model and req.model.strip() and req.model.strip() != "auto":
            mid = req.model.strip()
            entry = await chat_model_service.get_model(get_firestore_client(), mid)
            if entry and entry.get("enabled", True):
                test_model_override = {
                    "id": entry["id"], "slug": entry["openrouter_slug"],
                    "provider": (entry.get("provider") or "openrouter"),
                    "supports_cache": bool(entry.get("supports_cache", False)),
                    "reasoning": entry.get("reasoning", "low"),
                }
            else:
                # Not in the registry — treat the value as a raw OpenRouter slug.
                test_model_override = {
                    "id": mid, "slug": mid, "provider": "openrouter",
                    "supports_cache": False, "reasoning": "low",
                }

        # Web verse lookup: OpenRouter does web search via the ":online" slug suffix.
        # Only applies to an OpenRouter test model (Vertex-native has no such suffix).
        if (
            req.web_search
            and test_model_override
            and test_model_override.get("provider", "openrouter") == "openrouter"
            and not test_model_override["slug"].endswith(":online")
        ):
            test_model_override["slug"] += ":online"
            logger.info("prompt_test_web_search_enabled", slug=test_model_override["slug"])

        full_response: list[str] = []
        detected_lang: str = effective_language  # updated below after response
        # stage_result: the chat_flow stage that produced this reply, persisted
        # with the message below EXACTLY as the live /ws/chat path does. Without
        # it every panel row saved stage=None, which drops decide_stage() back to
        # verse-detection for the whole preview session — the RG-H53 bug, alive in
        # the panel only. That made the panel a different conversation engine from
        # the app (a verse-less deity re-issued WISDOM forever here), so the panel
        # could not be trusted to preview a persona or prompt change. Keep this in
        # step with chat.py.
        stage_result: dict = {}
        try:
            async for token in llm_svc.generate_stream(
                query=req.query,
                context_chunks=chunks,
                history=history,
                language=effective_language,
                god=god,
                uid=preview_uid,
                devotee_name=preview_name,
                system_prompt_override=effective_system_override,
                augmented_query_template_override=req.augmented_query_template_override,
                greeting_template_override=req.greeting_template_override,
                chat_model_override=test_model_override,
                apply_production_model=False,
                stage_result=stage_result,
                flow_profile_id=req.profile_id,
                v20_plan=v20_plan,
            ):
                full_response.append(token)
                yield f"data: {_json.dumps({'type': 'token', 'content': token})}\n\n"

            yield f"data: {_json.dumps({'type': 'done'})}\n\n"

            answer = "".join(full_response)

            # ── Post-stream citation sanitizer ─────────────────────────────
            # Any blockquote citing a scripture not in the retrieved context is
            # hallucinated — strip it so cross-deity citations never persist.
            # Works for all deities without any per-deity configuration.
            from app.services.llm import (  # noqa: PLC0415
                _sanitize_response_citations,
                _sanitize_response_conduct,
                _strip_citation_verse_numbers,
                build_allowed_citation_titles,
            )
            _allowed_titles = build_allowed_citation_titles(chunks, god=god)
            _sanitized = _sanitize_response_citations(answer, _allowed_titles)
            # Conduct guard (RG-H60) — kept identical to the live chat path so the
            # panel preview shows exactly what a user would get.
            _sanitized = _sanitize_response_conduct(_sanitized)
            # Verse numbers in the panel are governed by the TEST scope of the live
            # settings (independent of the live app's scope), so you can tune the
            # panel separately and later flip the app. The per-request test flags
            # still FORCE-keep for issue-14 experiments even if the test scope is off.
            _test_show_numbers = await chat_settings_service.resolve_show_verse_numbers(
                get_firestore_client(), scope="test"
            )
            _keep_numbers = (
                _test_show_numbers
                or req.show_verse_numbers
                or req.verse_from_knowledge
                or req.web_search
            )
            if chunks and not _keep_numbers:
                _sanitized = _strip_citation_verse_numbers(_sanitized)
            if _sanitized != answer:
                logger.warning(
                    "citation_sanitizer_applied_admin",
                    deity=god,
                    original_len=len(answer),
                    sanitized_len=len(_sanitized),
                )
                yield f"data: {_json.dumps({'type': 'correction', 'text': _sanitized})}\n\n"
                answer = _sanitized
            # ── End sanitizer ──────────────────────────────────────────────

            # Save history FIRST — before suggestions — so that if the user
            # sends a follow-up immediately after receiving 'done', the next
            # request already finds the saved context in Firestore.
            if history_svc and req.session_id:
                await history_svc.add_message(req.session_id, "user", req.query)
                source_ids = [c.chunk_id for c in chunks] if return_preview else []
                await history_svc.add_message(
                    req.session_id, "assistant", answer, stage=stage_result.get("stage"),
                    **({"source_ids": source_ids} if source_ids else {}),
                    **({"issue_id": ret["issue_id"]} if ret else {}),
                )
                if return_preview:
                    await devotee_issues.process_turn(
                        get_firestore_client(), preview_uid, god, req.session_id, history, req.query, answer,
                        stage_result.get("stage"), source_ids, llm_svc.read_issue_message,
                        **({"pre_read": ret["pre_read"], "target_id": ret["issue_id"]} if ret else {}),
                    )

            # In voice mode, detect the actual language of the AI response
            # (which mirrors what Gemini chose) and emit it so the frontend
            # uses the right TTS voice. langdetect is much more reliable than
            # Unicode-range heuristics for Romanized Hindi.
            if req.voice_mode and answer:
                try:
                    from langdetect import detect  # noqa: PLC0415
                    _dl = detect(answer)
                    _supported = {"en", "hi", "sa", "te", "ta", "bn", "mr"}
                    if _dl in _supported:
                        detected_lang = _dl
                except Exception:
                    pass
                yield f"data: {_json.dumps({'type': 'detected_language', 'language': detected_lang})}\n\n"

            # Suggested follow-up queries
            try:
                suggestions = await llm_svc.generate_suggestions(
                    req.query, answer, effective_language, history=history,
                    stage=stage_result.get("stage"),
                    companion=bool(stage_result.get("companion")),
                    v20=bool(stage_result.get("v20")),
                )
                if suggestions:
                    yield f"data: {_json.dumps({'type': 'suggestions', 'suggestions': suggestions})}\n\n"
            except Exception as exc:
                logger.warning("prompt_test_suggestions_failed", error=str(exc))

            # History already saved above before suggestions.

        except Exception as exc:
            logger.error("prompt_test_llm_error", error=str(exc))
            yield f"data: {_json.dumps({'type': 'error', 'message': str(exc)})}\n\n"

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class ProfileUpsert(BaseModel):
    name: str
    type: str = "base"
    users: str = "all"
    description: str = ""
    active: bool = False
    system_prompt: str
    augmented_query_template: str
    greeting_template: str


@router.post("/profiles/{profile_id}")
async def upsert_profile(profile_id: str, req: ProfileUpsert, request: Request) -> dict[str, Any]:
    identity = await _resolve_identity(request)
    db = get_firestore_client()
    try:
        return await config_profile_service.upsert_profile(
            db, profile_id, req.model_dump(), updated_by=_actor_label(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/profiles/{profile_id}")
async def delete_profile(profile_id: str) -> dict[str, Any]:
    db = get_firestore_client()
    try:
        return await config_profile_service.delete_profile(db, profile_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class ProfileToggleRequest(BaseModel):
    active: bool


@router.post("/profiles/{profile_id}/toggle")
async def toggle_profile(profile_id: str, req: ProfileToggleRequest, request: Request) -> dict[str, Any]:
    identity = await _resolve_identity(request)
    db = get_firestore_client()
    try:
        return await config_profile_service.toggle_active(db, profile_id, req.active, by=_actor_label(identity))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CHAT MODEL — OpenRouter model registry + live switch (A/B testing toggle)
#
# Pick which LLM generates replies, live, from the admin panel:
#   GET    /chat-models           — list registry entries
#   POST   /chat-models/{id}      — add/update a model (OpenRouter slug + flags)
#   DELETE /chat-models/{id}      — remove a model
#   GET    /chat-model            — current live selection
#   PUT    /chat-model            — set selection ("auto" = per-language routing)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class ChatModelUpsert(BaseModel):
    label: str = ""
    openrouter_slug: str
    # Where the model runs: "openrouter" (gateway, any model) or "vertex" (native
    # Gemini, lower latency for Google models — must exist in the Vertex region).
    provider: str = "openrouter"
    supports_cache: bool = False
    reasoning: str = "low"
    enabled: bool = True


class ChatModelSelect(BaseModel):
    # `model_id` lives in Pydantic's protected "model_" namespace; opt out of the
    # warning since it is just our registry id, not a Pydantic model field.
    model_config = {"protected_namespaces": ()}
    model_id: str  # registry id, or "auto" for per-language routing


@router.get("/chat-models")
async def list_chat_models() -> dict[str, Any]:
    db = get_firestore_client()
    return {"models": await chat_model_service.list_models(db)}


@router.post("/chat-models/{model_id}")
async def upsert_chat_model(model_id: str, req: ChatModelUpsert, request: Request) -> dict[str, Any]:
    identity = await _resolve_identity(request)
    db = get_firestore_client()
    try:
        return await chat_model_service.upsert_model(
            db, model_id, req.model_dump(), updated_by=_actor_label(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/chat-models/{model_id}")
async def delete_chat_model(model_id: str) -> dict[str, Any]:
    db = get_firestore_client()
    return await chat_model_service.delete_model(db, model_id)


# `slot`: "chat" (the reply), "suggestions" (follow-up chips) or "memory" (the
# devotee-memory summariser). Each picks from the same chat_models registry.
@router.get("/chat-model")
async def get_chat_model(slot: str = "chat") -> dict[str, Any]:
    """Current live selection (raw) plus the resolved model it points at."""
    db = get_firestore_client()
    try:
        selection = await chat_model_service.get_active_selection(db, slot)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    resolved = await chat_model_service.resolve_active_model(db, slot)
    return {"selection": selection, "resolved": resolved}


@router.put("/chat-model")
async def set_chat_model(req: ChatModelSelect, request: Request, slot: str = "chat") -> dict[str, Any]:
    identity = await _resolve_identity(request)
    db = get_firestore_client()
    try:
        return await chat_model_service.set_active(
            db, req.model_id, by=_actor_label(identity), slot=slot,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ── Chat settings — two scopes: "test" (this panel) and "live" (app chat) ────
class ChatScopeSettings(BaseModel):
    # Which scope to change: "test" = RAG panel preview, "live" = real app chat.
    scope: str = "live"
    # Both optional: send only the flag(s) you want to change; the rest are left
    # untouched. rag_enabled is the master retrieval switch (RAG on/off in one flip).
    rag_enabled: Optional[bool] = None
    show_verse_numbers: Optional[bool] = None
    return_chat_enabled: Optional[bool] = None


@router.get("/chat-settings")
async def get_chat_settings() -> dict[str, Any]:
    """Both scopes of the live settings: {"test": {...}, "live": {...}, ...}."""
    db = get_firestore_client()
    return await chat_settings_service.get_settings(db)


@router.put("/chat-settings")
async def set_chat_settings(req: ChatScopeSettings, request: Request) -> dict[str, Any]:
    """Flip a chat setting for one scope (test panel or live app) — no redeploy."""
    identity = await _resolve_identity(request)
    db = get_firestore_client()
    try:
        return await chat_settings_service.update_settings(
            db,
            req.scope,
            rag_enabled=req.rag_enabled,
            show_verse_numbers=req.show_verse_numbers,
            return_chat_enabled=req.return_chat_enabled,
            by=_actor_label(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# ANALYTICS
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@router.get("/analytics/overview")
async def analytics_overview() -> dict[str, Any]:
    """One-shot payload for the Analytics page."""
    db = get_firestore_client()
    return await analytics_service.dashboard_overview(db)


@router.get("/analytics/scriptures-summary")
async def analytics_scriptures_summary() -> dict[str, Any]:
    db = get_firestore_client()
    return await analytics_service.scriptures_summary(db)


@router.get("/analytics/queries-per-day")
async def analytics_queries_per_day(days: int = 7) -> dict[str, Any]:
    db = get_firestore_client()
    return await analytics_service.queries_per_day(db, days=days)


@router.get("/analytics/trending")
async def analytics_trending(limit: int = 10, days: int = 30) -> dict[str, Any]:
    db = get_firestore_client()
    return await analytics_service.trending_queries(db, limit=limit, days=days)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# SCRIPTURE UPLOAD — same as before, but the listing uses analytics_service
# so the "(0)" bug is fixed.
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class PreflightRequest(BaseModel):
    filenames: list[str]


@router.post("/scriptures/preflight")
async def preflight_scripture_upload(req: PreflightRequest) -> dict[str, Any]:
    db = get_firestore_client()
    items = []
    for name in req.filenames:
        stem = name.rsplit(".", 1)[0] if "." in name else name
        god, book, lang = parse_filename(stem)

        if not god or not book or lang == "auto":
            items.append({
                "filename": name, "god": god, "book": book, "language": lang,
                "doc_id": "", "title": "", "existing_chunks": 0,
                "action": "skip_unparseable", "parseable": False,
                "note": "Filename must be godName_bookName_language.txt",
            })
            continue

        doc_id = f"{god}_{book}"
        existing = await archive_service.count_existing_chunks(db, doc_id=doc_id, language=lang)
        items.append({
            "filename": name, "god": god, "book": book, "language": lang,
            "doc_id": doc_id, "title": get_book_title(book),
            "existing_chunks": existing,
            "action": "replace" if existing > 0 else "new",
            "parseable": True,
        })

    return {
        "items": items,
        "summary": {
            "total": len(items),
            "new": sum(1 for i in items if i["action"] == "new"),
            "replace": sum(1 for i in items if i["action"] == "replace"),
            "unparseable": sum(1 for i in items if i["action"] == "skip_unparseable"),
        },
    }


async def _run_ingest_via_real_service(
    god: str, book: str, language_code: str, text: str, source_filename: str,
) -> dict[str, Any]:
    svc = get_ingestion_service()
    title = f"{god.title()} - {get_book_title(book)}" if god else get_book_title(book)
    doc = await svc.ingest_document(
        title=title, text=text, source=source_filename, language=language_code,
        metadata={
            "filename": source_filename, "god": god, "book": book,
            "language": language_code, "uploaded_via": "admin_panel",
        },
    )
    return {
        "doc_id": doc.doc_id, "title": doc.title, "language": doc.language,
        "total_chunks": getattr(doc, "total_chunks", 0),
        "status": doc.status, "error_message": getattr(doc, "error_message", None),
    }


async def _sync_remote_config_safe(god, book, languages, chapters_count=0):
    try:
        from app.services.remote_config_service import get_remote_config_service
        rc = get_remote_config_service()
        return await rc.sync_after_scripture_upload(
            god=god, book=book, book_title=get_book_title(book),
            chapters_count=chapters_count, languages=languages,
        )
    except Exception as exc:
        logger.warning("rc_sync_failed", god=god, book=book, error=str(exc))
        return {"error": str(exc), "gods_changed": False, "books_changed": False}


async def _update_job(db, job_id, patch):
    patch["updated_at"] = datetime.now(timezone.utc)
    await db.collection("ingestion_jobs").document(job_id).update(patch)


@router.post("/scriptures/upload-bulk", status_code=202)
async def upload_bulk_scriptures(
    request: Request,
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    create_backup: bool = Form(True),
    sync_remote_config: bool = Form(True),
):
    if not files:
        raise HTTPException(status_code=400, detail="At least one file required")

    db = get_firestore_client()
    identity = await _resolve_identity(request)
    actor = _actor_label(identity)
    job_id = f"bulk_{uuid.uuid4().hex[:12]}"

    parsed_files = []
    for upload in files:
        raw = await upload.read()
        try:
            text = raw.decode("utf-8", errors="replace")
        except Exception:
            text = ""
        stem = (upload.filename or "").rsplit(".", 1)[0]
        god, book, lang = parse_filename(stem)
        parsed_files.append({
            "filename": upload.filename or "", "god": god, "book": book,
            "language": lang, "text": text, "text_len": len(text),
        })

    await db.collection("ingestion_jobs").document(job_id).set({
        "job_id": job_id, "type": "bulk_upload", "status": "processing",
        "total_files": len(parsed_files), "completed_files": 0,
        "files": {
            str(i): {"filename": p["filename"], "god": p["god"], "book": p["book"],
                     "language": p["language"], "status": "queued"}
            for i, p in enumerate(parsed_files)
        },
        "create_backup": create_backup, "sync_remote_config": sync_remote_config,
        "initiated_by": actor, "created_at": datetime.now(timezone.utc),
        "updated_at": datetime.now(timezone.utc),
    })

    async def _do_bulk():
        books_touched = {}
        for idx, p in enumerate(parsed_files):
            entry = {
                "filename": p["filename"], "god": p["god"], "book": p["book"],
                "language": p["language"], "status": "processing",
            }
            try:
                if not p["god"] or not p["book"] or p["language"] == "auto":
                    entry.update({"status": "skipped", "error": "Unparseable filename"})
                elif not p["text"].strip():
                    entry.update({"status": "skipped", "error": "Empty file"})
                else:
                    doc_id = f"{p['god']}_{p['book']}"
                    if create_backup:
                        archive_info = await archive_service.archive_and_delete(
                            db, doc_id=doc_id, language=p["language"], archived_by=actor,
                        )
                    else:
                        old = await db.collection("chunks").where(
                            filter=FieldFilter("doc_id", "==", doc_id)
                        ).where(filter=FieldFilter("language", "==", p["language"])).get()
                        for o in old:
                            await o.reference.delete()
                        archive_info = {"archived_count": 0, "archive_batch_id": None}

                    result = await _run_ingest_via_real_service(
                        god=p["god"], book=p["book"], language_code=p["language"],
                        text=p["text"], source_filename=p["filename"],
                    )
                    entry.update({
                        "status": result["status"],
                        "chunks_created": result.get("total_chunks", 0),
                        "chunks_archived": archive_info["archived_count"],
                        "archive_batch_id": archive_info["archive_batch_id"],
                        "ingested_doc_id": result["doc_id"],
                        "error": result.get("error_message"),
                    })
                    key = f"{p['god']}_{p['book']}"
                    if key not in books_touched:
                        books_touched[key] = {"god": p["god"], "book": p["book"], "languages": set()}
                    books_touched[key]["languages"].add(p["language"])
            except Exception as exc:
                logger.error("bulk_file_failed", filename=p["filename"], error=str(exc))
                entry.update({"status": "error", "error": str(exc)})

            await _update_job(db, job_id, {f"files.{idx}": entry, "completed_files": idx + 1})

        rc_changelogs = []
        if sync_remote_config and books_touched:
            for key, info in books_touched.items():
                changelog = await _sync_remote_config_safe(
                    god=info["god"], book=info["book"], languages=sorted(info["languages"]),
                )
                rc_changelogs.append({"god": info["god"], "book": info["book"], "changelog": changelog})

        await _update_job(db, job_id, {
            "status": "complete",
            "remote_config_changelogs": rc_changelogs,
            "finished_at": datetime.now(timezone.utc),
        })

    background_tasks.add_task(_do_bulk)
    return {"job_id": job_id, "status": "processing", "total_files": len(parsed_files)}


@router.get("/jobs/{job_id}")
async def get_job_status(job_id: str) -> dict[str, Any]:
    db = get_firestore_client()
    doc = await db.collection("ingestion_jobs").document(job_id).get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Job not found")
    data = doc.to_dict() or {}
    files_map = data.get("files") or {}
    if isinstance(files_map, dict):
        indexed = sorted(
            ((int(k), v) for k, v in files_map.items() if k.isdigit()),
            key=lambda kv: kv[0],
        )
        data["files"] = [v for _, v in indexed]
    return data


@router.get("/scriptures")
async def list_scriptures() -> dict[str, Any]:
    """NOW uses analytics_service — counts come from the chunks collection,
    so per-language counts are always accurate regardless of how data was
    originally ingested. Fixes the '(0)' bug."""
    db = get_firestore_client()
    summary = await analytics_service.scriptures_summary(db)
    # Reshape to the structure the frontend expects
    return {
        "scriptures": [
            {
                "doc_id": f"{b['god']}_{b['book']}",
                "god": b["god"], "book": b["book"], "title": b["title"],
                "languages": {
                    lang: {"status": "ready", "chunks": count}
                    for lang, count in b["languages"].items()
                },
                "total_chunks": b["total_chunks"],
            }
            for b in summary["books"]
        ],
        "totals": {k: summary[k] for k in ("total_books", "total_chunks", "total_gods")},
    }


@router.delete("/scriptures/{god}/{book}")
async def delete_scripture(god: str, book: str, language: str = "", request: Request = None) -> dict[str, Any]:
    db = get_firestore_client()
    doc_id = f"{god.lower()}_{book.lower()}"
    q = db.collection("chunks").where(filter=FieldFilter("doc_id", "==", doc_id))
    if language:
        q = q.where(filter=FieldFilter("language", "==", language))
    chunks = await q.get()
    for c in chunks:
        await c.reference.delete()

    doc_q = db.collection("documents").where(filter=FieldFilter("metadata.god", "==", god.lower())).where(filter=FieldFilter("metadata.book", "==", book.lower()))
    if language:
        doc_q = doc_q.where(filter=FieldFilter("language", "==", language))
    docs_to_del = await doc_q.get()
    for d in docs_to_del:
        await d.reference.delete()

    return {
        "status": "deleted", "doc_id": doc_id,
        "language": language or "all",
        "chunks_deleted": len(chunks),
        "document_records_deleted": len(docs_to_del),
    }


@router.get("/archives")
async def list_archives(limit: int = 50) -> dict[str, Any]:
    db = get_firestore_client()
    return {"archives": await archive_service.list_recent_archives(db, limit=limit)}


@router.post("/archives/{batch_id}/rollback")
async def rollback_archive(batch_id: str) -> dict[str, Any]:
    db = get_firestore_client()
    try:
        return await archive_service.rollback(db, archive_batch_id=batch_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/archives/purge")
async def purge_old_archives_endpoint(days: Optional[int] = None) -> dict[str, Any]:
    db = get_firestore_client()
    return await archive_service.purge_old_archives(db, retention_days=days)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# API KEYS
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class CreateKeyRequest(BaseModel):
    name: str
    expires_at: Optional[str] = None


@router.post("/api-keys")
async def create_key(req: CreateKeyRequest, request: Request) -> dict[str, Any]:
    db = get_firestore_client()
    identity = await _resolve_identity(request)
    expires = None
    if req.expires_at:
        try:
            expires = datetime.fromisoformat(req.expires_at.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(status_code=400, detail="expires_at must be ISO8601")
    return await api_key_service.create_api_key(
        db=db, name=req.name, created_by=_actor_label(identity), expires_at=expires,
    )


@router.get("/api-keys")
async def list_keys() -> dict[str, Any]:
    db = get_firestore_client()
    return {"keys": await api_key_service.list_api_keys(db)}


class RevokeKeyRequest(BaseModel):
    key_hash_preview: str


@router.post("/api-keys/revoke")
async def revoke_key(req: RevokeKeyRequest, request: Request) -> dict[str, Any]:
    db = get_firestore_client()
    identity = await _resolve_identity(request)
    try:
        return await api_key_service.revoke_api_key(
            db=db, key_hash_preview=req.key_hash_preview, revoked_by=_actor_label(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api-keys/reactivate")
async def reactivate_key(req: RevokeKeyRequest, request: Request) -> dict[str, Any]:
    db = get_firestore_client()
    identity = await _resolve_identity(request)
    try:
        return await api_key_service.reactivate_api_key(
            db=db, key_hash_preview=req.key_hash_preview, reactivated_by=_actor_label(identity),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# REMOTE CONFIG
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _get_rc_service():
    from app.services.remote_config_service import get_remote_config_service
    return get_remote_config_service()


@router.get("/remote-config")
async def get_remote_config() -> dict[str, Any]:
    try:
        rc = _get_rc_service()
        gods = await rc.get_current_gods()
        god_books = await rc.get_current_god_books()
        return {"gods": gods, "god_books": god_books}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Remote Config read failed: {exc}")


@router.post("/remote-config/sync")
async def force_sync_remote_config() -> dict[str, Any]:
    try:
        rc = _get_rc_service()
        return await rc.force_sync_all()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Sync failed: {exc}")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# SETTINGS
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@router.get("/settings")
async def get_settings_endpoint() -> dict[str, Any]:
    db = get_firestore_client()
    doc = await db.collection("settings").document("admin").get()
    data = (doc.to_dict() if doc.exists else {}) or {}
    return {
        "archive_retention_days": data.get(
            "archive_retention_days", archive_service.DEFAULT_RETENTION_DAYS
        ),
    }


class SettingsUpdate(BaseModel):
    archive_retention_days: Optional[int] = None


@router.post("/settings")
async def update_settings_endpoint(req: SettingsUpdate) -> dict[str, Any]:
    db = get_firestore_client()
    if req.archive_retention_days is not None:
        try:
            await archive_service.set_retention_days(db, req.archive_retention_days)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    return await get_settings_endpoint()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CLIENTS — skeleton returning mock for now (no real DB yet per the user's request)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# ── Deity-Scripture Mappings ─────────────────────────────────────────────────
#
# Stores which scripture books belong to which deity, plus an optional alias
# (corpus_god) that maps the deity key used in the app to the `god` field value
# stored on Firestore chunks (useful when the display name differs from the
# corpus folder name, e.g. "khatushyam" → "khatushaam").
#
# Firestore collection:  deity_mappings/{deity_key}
# Document fields:
#   corpus_god      str   — god field value in chunks (default = deity_key)
#   allowed_books   list  — restrict retrieval to these book IDs ([] = all)
#   display_name    str   — human-readable name for the admin UI
#   updated_at      str   — ISO timestamp of last save
#
# GET  /deity-mappings           — list all mappings
# PUT  /deity-mappings/{deity}   — upsert mapping for a deity
# DELETE /deity-mappings/{deity} — remove a mapping (reverts to default)

_DEITY_MAPPINGS_COLLECTION = "deity_mappings"


class DeityMappingUpsert(BaseModel):
    corpus_god: Optional[str] = None       # alias to Firestore god field; defaults to deity key
    allowed_books: list[str] = []          # empty = unrestricted
    display_name: Optional[str] = None
    pooja_guide_books: list[str] = []       # book IDs for targeted puja retrieval (multiple allowed)


@router.get("/deity-mappings")
async def list_deity_mappings() -> dict[str, Any]:
    """Return all deity-scripture mappings stored in Firestore."""
    db = get_firestore_client()

    # Load mappings
    mapping_docs = await db.collection(_DEITY_MAPPINGS_COLLECTION).get()
    mappings: dict[str, Any] = {}
    for doc in mapping_docs:
        mappings[doc.id] = doc.to_dict()

    # Load all available scriptures so the UI can show the full pick list
    summary = await analytics_service.scriptures_summary(db)
    available = [
        {"god": b["god"], "book": b["book"], "title": b.get("title", b["book"])}
        for b in summary.get("books", [])
    ]

    return {"mappings": mappings, "available_scriptures": available}


@router.put("/deity-mappings/{deity}")
async def upsert_deity_mapping(deity: str, req: DeityMappingUpsert) -> dict[str, Any]:
    """Create or update the scripture mapping for a deity."""
    db = get_firestore_client()
    deity_key = deity.lower().strip()
    now = _utcnow_iso()

    patch: dict[str, Any] = {
        "allowed_books": req.allowed_books,
        "updated_at": now,
    }
    if req.corpus_god is not None:
        patch["corpus_god"] = req.corpus_god.lower().strip()
    if req.display_name is not None:
        patch["display_name"] = req.display_name
    patch["pooja_guide_books"] = [b.lower().strip() for b in req.pooja_guide_books if b.strip()]

    await db.collection(_DEITY_MAPPINGS_COLLECTION).document(deity_key).set(patch, merge=True)
    doc = await db.collection(_DEITY_MAPPINGS_COLLECTION).document(deity_key).get()
    return {"deity": deity_key, "mapping": doc.to_dict()}


@router.delete("/deity-mappings/{deity}")
async def delete_deity_mapping(deity: str) -> dict[str, Any]:
    """Remove a deity mapping (deity reverts to default: corpus_god = deity key, all books allowed)."""
    db = get_firestore_client()
    deity_key = deity.lower().strip()
    doc = await db.collection(_DEITY_MAPPINGS_COLLECTION).document(deity_key).get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail=f"No mapping found for deity {deity_key!r}")
    await db.collection(_DEITY_MAPPINGS_COLLECTION).document(deity_key).delete()
    return {"deity": deity_key, "deleted": True}


def _utcnow_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


# ── Deity Personas (chat identity layer) ─────────────────────────────────────
#
# Admin editing of the per-deity CHAT persona (identity + voice + scripture
# canon), Phase B of the per-deity prompt layer. Code defaults live in
# app/services/prompt_deities.py; overrides are stored PER-FIELD on the same
# deity_mappings/{canonical_god} record and overlaid at chat time by
# deity_profile_service. See DEITY_PROMPT_LAYER.md.
#
# GET    /deity-personas          — all deities: effective persona + overrides
# GET    /deity-personas/{god}    — one deity: effective persona + overrides
# PUT    /deity-personas/{god}    — save field overrides (merge)
# DELETE /deity-personas/{god}    — revert to code defaults (clear persona fields)

_PERSONA_STR_FIELDS = ("display_name", "identity", "personality", "format_example", "behavior_overrides", "examples", "companion_examples", "practice_source")


class DeityScriptureIn(BaseModel):
    name: str
    addressed_to: str = ""
    about_deity: bool = False


class DeityPersonaUpsert(BaseModel):
    display_name: Optional[str] = None
    identity: Optional[str] = None
    personality: Optional[str] = None
    allowed_scriptures: Optional[list[DeityScriptureIn]] = None
    forbidden_scriptures: Optional[list[str]] = None
    format_example: Optional[str] = None
    behavior_overrides: Optional[str] = None
    examples: Optional[str] = None
    companion_examples: Optional[str] = None
    practice_source: Optional[str] = None


def _effective_persona_entry(code_key: str, record: dict, builtin: bool) -> dict:
    from app.services import deity_profile_service          # noqa: PLC0415
    from app.services.prompt_deities import persona_to_dict, resolve_persona  # noqa: PLC0415
    code_persona, _ = resolve_persona(code_key)
    effective, _ = deity_profile_service.overlay_from_record(code_persona, record)
    return {
        "effective": persona_to_dict(effective),
        "overrides": deity_profile_service.extract_overrides(record),
        "builtin": builtin,
    }


@router.get("/deity-personas")
async def list_deity_personas() -> dict[str, Any]:
    """All deity chat personas: code defaults overlaid with Firestore edits, plus
    which fields are currently overridden. Includes Firestore-only deities (a
    persona defined purely in the admin panel without a code entry)."""
    from app.services.prompt_deities import DEITY_PERSONAS   # noqa: PLC0415
    from app.services import deity_profile_service           # noqa: PLC0415

    db = get_firestore_client()
    docs = await db.collection(_DEITY_MAPPINGS_COLLECTION).get()
    records = {d.id: (d.to_dict() or {}) for d in docs}

    personas: dict[str, Any] = {}
    for key in DEITY_PERSONAS:
        personas[key] = _effective_persona_entry(key, records.get(key, {}), builtin=True)
    # Firestore-only deities: a record with persona overrides but no code persona.
    for key, rec in records.items():
        if key in personas:
            continue
        if deity_profile_service.extract_overrides(rec):
            personas[key] = _effective_persona_entry(key, rec, builtin=False)

    return {"personas": personas}


@router.get("/deity-personas/{god}")
async def get_deity_persona(god: str, version: Optional[str] = None) -> dict[str, Any]:
    """One deity's effective chat persona + its Firestore overrides.
    ?version=v22: that version's own copy (normal persona + the version's deltas)."""
    from app.services.prompt_deities import normalize_god_key  # noqa: PLC0415
    from app.services.prompt_deities import DEITY_PERSONAS      # noqa: PLC0415

    db = get_firestore_client()
    key = normalize_god_key(god)
    doc = await db.collection(_DEITY_MAPPINGS_COLLECTION).document(key).get()
    record = (doc.to_dict() or {}) if doc.exists else {}
    if version:
        return {"deity": key, "version": version,
                **(await _versioned_persona_entry(db, key, record, version))}
    return {"deity": key, **_effective_persona_entry(key, record, builtin=key in DEITY_PERSONAS)}


async def _versioned_persona_entry(db, key: str, base_record: dict, version: str) -> dict:
    """A version's god file: code persona + deity_mappings deltas + the version's deltas."""
    from app.services import deity_profile_service          # noqa: PLC0415
    from app.services.prompt_deities import persona_to_dict, resolve_persona  # noqa: PLC0415
    coll = deity_profile_service.version_collection(version)
    if coll is None:
        raise HTTPException(status_code=400, detail=f"no versioned god files for {version!r}")
    vdoc = await db.collection(coll).document(key).get()
    vrecord = (vdoc.to_dict() or {}) if vdoc.exists else {}
    code_persona, _ = resolve_persona(key)
    base, _ = deity_profile_service.overlay_from_record(code_persona, base_record)
    effective, _ = deity_profile_service.overlay_from_record(base, vrecord)
    return {"effective": persona_to_dict(effective),
            "overrides": deity_profile_service.extract_overrides(vrecord)}


@router.put("/deity-personas/{god}")
async def upsert_deity_persona(god: str, req: DeityPersonaUpsert,
                               version: Optional[str] = None) -> dict[str, Any]:
    """Save persona field overrides for a deity (merge). Only provided fields are
    written; omitted fields keep inheriting the code default. Retrieval mapping
    fields on the same record are untouched."""
    from app.services.prompt_deities import normalize_god_key, DEITY_PERSONAS  # noqa: PLC0415
    from app.services import deity_profile_service                            # noqa: PLC0415

    db = get_firestore_client()
    key = normalize_god_key(god)

    patch: dict[str, Any] = {"updated_at": _utcnow_iso()}
    for f in _PERSONA_STR_FIELDS:
        v = getattr(req, f)
        if v is not None:
            patch[f] = v
    if req.allowed_scriptures is not None:
        patch["allowed_scriptures"] = [
            {"name": s.name.strip(), "addressed_to": (s.addressed_to or "").strip(), "about_deity": bool(s.about_deity)}
            for s in req.allowed_scriptures if s.name.strip()
        ]
    if req.forbidden_scriptures is not None:
        patch["forbidden_scriptures"] = [x.strip() for x in req.forbidden_scriptures if x.strip()]

    if version:
        # ?version=v22 writes ONLY that version's own copy; live god files are untouched.
        coll = deity_profile_service.version_collection(version)
        if coll is None:
            raise HTTPException(status_code=400, detail=f"no versioned god files for {version!r}")
        await db.collection(coll).document(key).set(patch, merge=True)
        deity_profile_service.invalidate_cache(key)
        doc = await db.collection(_DEITY_MAPPINGS_COLLECTION).document(key).get()
        record = (doc.to_dict() or {}) if doc.exists else {}
        return {"deity": key, "version": version,
                **(await _versioned_persona_entry(db, key, record, version))}

    await db.collection(_DEITY_MAPPINGS_COLLECTION).document(key).set(patch, merge=True)
    deity_profile_service.invalidate_cache(key)

    doc = await db.collection(_DEITY_MAPPINGS_COLLECTION).document(key).get()
    record = doc.to_dict() or {}
    return {"deity": key, **_effective_persona_entry(key, record, builtin=key in DEITY_PERSONAS)}


@router.delete("/deity-personas/{god}")
async def revert_deity_persona(god: str) -> dict[str, Any]:
    """Clear ALL persona overrides for a deity (revert to code defaults) without
    touching the retrieval mapping fields on the same record."""
    from google.cloud.firestore_v1 import DELETE_FIELD       # noqa: PLC0415
    from app.services.prompt_deities import normalize_god_key, DEITY_PERSONAS  # noqa: PLC0415
    from app.services import deity_profile_service                            # noqa: PLC0415

    db = get_firestore_client()
    key = normalize_god_key(god)
    clear = {f: DELETE_FIELD for f in _PERSONA_STR_FIELDS}
    clear["allowed_scriptures"] = DELETE_FIELD
    clear["forbidden_scriptures"] = DELETE_FIELD
    clear["updated_at"] = _utcnow_iso()
    await db.collection(_DEITY_MAPPINGS_COLLECTION).document(key).set(clear, merge=True)
    deity_profile_service.invalidate_cache(key)

    doc = await db.collection(_DEITY_MAPPINGS_COLLECTION).document(key).get()
    record = (doc.to_dict() or {}) if doc.exists else {}
    return {"deity": key, "reverted": True, **_effective_persona_entry(key, record, builtin=key in DEITY_PERSONAS)}


# ── Clients ───────────────────────────────────────────────────────────────────

@router.get("/clients")
async def list_clients() -> dict[str, Any]:
    """SKELETON: no clients collection exists yet. Returns mock data so the
    frontend Clients page renders. When you add a real 'clients' Firestore
    collection, replace this body with a proper list query."""
    return {
        "clients": [
            {
                "id": "mock-1", "name": "Temple App Inc.",
                "email": "admin@templeapp.in", "plan": "Pro",
                "queries": "45.2K", "status": "active", "since": "Nov 2025",
                "is_mock": True,
            },
            {
                "id": "mock-2", "name": "Bhakti.io",
                "email": "dev@bhakti.io", "plan": "Starter",
                "queries": "12.1K", "status": "active", "since": "Dec 2025",
                "is_mock": True,
            },
        ],
        "note": "Clients collection not yet implemented. This data is mocked.",
    }


# ── Notification broadcasts ───────────────────────────────────────────────────
# The panel's "Notifications" page. The FCM send itself lives on the MAIN
# server (which owns the device-token registry); this endpoint is a thin
# authenticated proxy so the admin secret never reaches the browser.
#
# Env (rag-engine service):
#   MAIN_SERVER_URL          — base URL of the main server Cloud Run service
#   MAIN_SERVER_ADMIN_SECRET — must equal the server's ADMIN_SECRET_KEY
#
# Every send is journaled to Firestore `broadcast_log` so the panel can show
# who sent what, when, and how many devices received it.

_BROADCAST_LOG_COLLECTION = "broadcast_log"


class BroadcastSendRequest(BaseModel):
    title: str
    body: str
    route: str = "/app/home"
    # Optional: send only to this uid's devices (safe test mode — local dev
    # shares the production Firestore token registry).
    test_uid: str = ""
    # Audience rules [{field, op, value}], checked on the server. Empty = everyone.
    audience: list[dict] = []


@router.post("/notifications/broadcast")
async def send_notification_broadcast(req: BroadcastSendRequest, request: Request) -> dict[str, Any]:
    """Send a custom push notification to ALL app users. Super-admin only."""
    identity = await _resolve_identity(request)
    if identity.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Super admin only")

    title = req.title.strip()
    body = req.body.strip()
    route = req.route.strip() or "/app/home"
    if not title or not body:
        raise HTTPException(status_code=400, detail="title and body are required")
    if not route.startswith("/app/"):
        raise HTTPException(status_code=400, detail="route must start with /app/")

    server_url = os.getenv("MAIN_SERVER_URL", "").rstrip("/")
    secret = os.getenv("MAIN_SERVER_ADMIN_SECRET", "")
    if not server_url or not secret:
        raise HTTPException(
            status_code=503,
            detail="Broadcast not configured — set MAIN_SERVER_URL and MAIN_SERVER_ADMIN_SECRET on the rag-engine service",
        )

    # Generous timeout: the server fans out to every registered device token.
    try:
        async with httpx.AsyncClient(timeout=300) as client:
            resp = await client.post(
                f"{server_url}/api/notifications/broadcast-custom",
                json={"title": title, "body": body, "route": route,
                      "test_uid": req.test_uid.strip(), "audience": req.audience},
                # NB: the server's require_admin_secret reads X-Admin-Key
                # (its docstring says X-Admin-Secret — the code wins).
                headers={"X-Admin-Key": secret},
            )
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"Could not reach main server: {e}")

    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=f"Server rejected broadcast: {resp.text[:300]}")

    sent = (resp.json() or {}).get("sent", 0)

    # Journal the send — best-effort, never fail the request over logging.
    try:
        db = get_firestore_client()
        await db.collection(_BROADCAST_LOG_COLLECTION).add({
            "title": title,
            "body": body,
            "route": route,
            "sent": sent,
            "test_uid": req.test_uid.strip(),  # non-empty = test send, not a real broadcast
            "audience": req.audience,
            "sent_by": identity.get("email") or identity.get("name") or "unknown",
            "sent_at": datetime.now(timezone.utc).isoformat(),
        })
    except Exception as e:  # pragma: no cover
        logger.warning("broadcast_log write failed: %s", e)

    return {"status": "ok", "sent": sent}


# ── User credits — proxied to the MAIN server, which owns users/{uid} ──────
# Same wiring as broadcast (MAIN_SERVER_URL + MAIN_SERVER_ADMIN_SECRET).
# `user` is a uid or a phone number; the server resolves it.

class UserGrantRequest(BaseModel):
    user: str
    messages: int


class UserUnlimitedRequest(BaseModel):
    user: str
    enabled: bool


async def _main_server_admin_call(
    method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 30,
) -> dict[str, Any]:
    server_url = os.getenv("MAIN_SERVER_URL", "").rstrip("/")
    secret = os.getenv("MAIN_SERVER_ADMIN_SECRET", "")
    if not server_url or not secret:
        raise HTTPException(status_code=503, detail="Set MAIN_SERVER_URL and MAIN_SERVER_ADMIN_SECRET on the rag-engine service")
    kw: dict[str, Any] = {"params": payload} if method == "GET" else {"json": payload}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.request(method, f"{server_url}{path}", headers={"X-Admin-Key": secret}, **kw)
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"Could not reach main server: {e}")
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=f"Server: {resp.text[:300]}")
    return resp.json()


async def _main_server_admin_post(path: str, payload: dict[str, Any], timeout: float = 30) -> dict[str, Any]:
    return await _main_server_admin_call("POST", path, payload, timeout)


async def _main_server_admin_get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    return await _main_server_admin_call("GET", path, params)


async def _require_super_admin(request: Request) -> dict[str, Any]:
    identity = await _resolve_identity(request)
    if identity.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Super admin only")
    return identity


@router.post("/users/grant-credits")
async def grant_user_credits(req: UserGrantRequest, request: Request) -> dict[str, Any]:
    """Hand-give free chat credits to one user. Super-admin only."""
    identity = await _require_super_admin(request)
    res = await _main_server_admin_post(
        "/api/devot-coins/admin/grant", {"user": req.user.strip(), "messages": req.messages})
    logger.info("panel grant_credits by=%s user=%s messages=%d", identity.get("email"), req.user, req.messages)
    return res


@router.post("/users/unlimited")
async def set_user_unlimited(req: UserUnlimitedRequest, request: Request) -> dict[str, Any]:
    """Turn unlimited chat on/off for one user (test/staff accounts). Super-admin only."""
    identity = await _require_super_admin(request)
    res = await _main_server_admin_post(
        "/api/devot-coins/admin/unlimited", {"user": req.user.strip(), "enabled": req.enabled})
    logger.info("panel set_unlimited by=%s user=%s enabled=%s", identity.get("email"), req.user, req.enabled)
    return res


@router.get("/notifications/broadcasts")
async def list_notification_broadcasts(request: Request, limit: int = 20) -> dict[str, Any]:
    """Recent broadcast history (newest first) for the panel."""
    identity = await _resolve_identity(request)
    if identity.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Super admin only")

    db = get_firestore_client()
    query = (
        db.collection(_BROADCAST_LOG_COLLECTION)
        .order_by("sent_at", direction="DESCENDING")
        .limit(max(1, min(limit, 100)))
    )
    items = [{"id": doc.id, **(doc.to_dict() or {})} async for doc in query.stream()]
    return {"broadcasts": items}


# ── Scheduled notifications — proxied to the MAIN server ──────────────────
# The queue (scheduled_notifications) lives in the server's (default) DB and is
# drained there by Cloud Scheduler every 30 min. The panel only creates, lists,
# cancels and previews. See docs/features/18-scheduled-notifications.md.

class ScheduleSendRequest(BaseModel):
    title: str
    body: str
    route: str = "/app/home"
    send_at: str              # ISO with offset, e.g. 2026-12-01T10:00:00+05:30
    repeat: str = "none"      # none | daily | weekly
    ends_at: str = ""
    audience: list[dict] = []
    test_uid: str = ""


class AudiencePreviewBody(BaseModel):
    audience: list[dict] = []


@router.post("/notifications/scheduled")
async def create_scheduled_notification(req: ScheduleSendRequest, request: Request) -> dict[str, Any]:
    """Queue a push for later (one-off, daily or weekly). Super-admin only."""
    identity = await _require_super_admin(request)
    payload = req.model_dump()
    payload["created_by"] = identity.get("email") or identity.get("name") or "unknown"
    res = await _main_server_admin_post("/api/notifications/scheduled", payload)
    logger.info("panel schedule_notification by=%s repeat=%s at=%s", payload["created_by"], req.repeat, req.send_at)
    return res


@router.get("/notifications/scheduled")
async def list_scheduled_notifications(request: Request, status: str = "pending") -> dict[str, Any]:
    await _require_super_admin(request)
    return await _main_server_admin_get("/api/notifications/scheduled", {"status": status, "limit": 100})


@router.post("/notifications/scheduled/{doc_id}/cancel")
async def cancel_scheduled_notification(doc_id: str, request: Request) -> dict[str, Any]:
    identity = await _require_super_admin(request)
    # Goes into the server URL path. Seeded rows have ids like 2026-08-26T1900.
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", doc_id):
        raise HTTPException(status_code=400, detail="bad id")
    res = await _main_server_admin_post(f"/api/notifications/scheduled/{doc_id}/cancel", {})
    logger.info("panel cancel_scheduled by=%s id=%s", identity.get("email"), doc_id)
    return res


@router.post("/notifications/audience/preview")
async def preview_notification_audience(req: AudiencePreviewBody, request: Request) -> dict[str, Any]:
    """Count users matching the rules. Reads every user doc on the server, so only on click."""
    await _require_super_admin(request)
    return await _main_server_admin_post(
        "/api/notifications/audience/preview", {"audience": req.audience}, timeout=120)


# ── Account deletion ─────────────────────────────────────────────────────────
# The server's DELETE /profile/me cannot reach this database, so it calls this
# with its X-API-Key. Only the person's own name is erased (and the records are
# marked deleted). Chats, memory notes, session summaries and short facts are
# KEPT on purpose: they are training / evaluation data and feed reuse of past
# answers. The uid is dead after deletion, so nothing is served back.
@router.post("/devotee-data/{uid}/forget-identity")
async def forget_devotee_identity(uid: str, request: Request) -> dict[str, Any]:
    await _require_super_admin(request)
    await devotee_profile.forget_identity(get_firestore_client(), uid)
    logger.info("devotee_identity_forgotten", uid=uid)
    return {"status": "identity_forgotten", "uid": uid}
