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
import pathlib
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Optional

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from app.dependencies import get_firestore_client, get_ingestion_service
from app.services import (
    admin_session_service,
    admin_user_service,
    analytics_service,
    api_key_service,
    archive_service,
    config_profile_service,
)
from app.utils.logging import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/admin/api", tags=["admin-v2"])

# ── Romanized Hindi word list — loaded from a single JSON file so new words
#    can be added without a code change or redeploy. Frontend fetches the same
#    list via GET /admin/api/hindi-roman-words.
_HINDI_ROMAN_CONFIG = pathlib.Path(__file__).parent.parent / "config_data" / "hindi_roman_words.json"

def _load_hindi_roman_words() -> set[str]:
    try:
        data = _json.loads(_HINDI_ROMAN_CONFIG.read_text(encoding="utf-8"))
        return set(data.get("words", []))
    except Exception as exc:
        logger.warning("hindi_roman_words_load_failed", error=str(exc))
        return set()

_HINDI_ROMAN_WORDS_TTS: set[str] = _load_hindi_roman_words()


@router.get("/hindi-roman-words")
async def get_hindi_roman_words():
    """Return the current Romanized Hindi detection word list.
    Frontend loads this once on startup so both sides stay in sync with
    the same source file — app/config_data/hindi_roman_words.json.
    """
    return {"words": sorted(_HINDI_ROMAN_WORDS_TTS)}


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
    """Used by frontend Analytics page header; also callable by llm.py."""
    db = get_firestore_client()
    prof = await config_profile_service.resolve_active_profile(db)
    return prof or {}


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
# Voice list: Aoede, Charon, Fenrir, Kore, Puck, Proteus, Orus, Schedar,
#             Achird, Gacrux, Leda, Orbit, Pegasus, Pulcherrima, Zephyr, etc.
_GEMINI_DEITY_CFG: dict[str, dict] = {
    # Kore is female — Krishna needs a warm *male* voice. Puck: bright, intimate, youthful.
    "krishna": {
        "voice": "Puck",
        "style": "Speak as a warm, intimate, slightly playful male voice — confident yet tender. "
                 "Natural conversational pace. Like a beloved friend who happens to be God.",
    },
    # Charon is naturally deep; no need to force slowness — let the natural cadence breathe.
    "shiva": {
        "voice": "Charon",
        "style": "Speak at a normal, confident pace. Deep and calm, but not slow. "
                 "Direct and absolute, like one who has nothing to prove.",
    },
    "rama": {
        "voice": "Schedar",
        "style": "Speak with noble composure — measured, gentle, dignified. "
                 "Warm like a wise king who has borne great suffering with grace.",
    },
    "devi": {
        "voice": "Aoede",
        "style": "Speak with fierce maternal power — strong, clear, deeply loving. "
                 "The divine mother: protective and empowering.",
    },
    "hanuman": {
        "voice": "Fenrir",
        "style": "Speak with warm, devoted energy — encouraging, like a beloved elder brother "
                 "who believes in you completely. Humble, joyful, radiant.",
    },
    "ganesh": {
        "voice": "Gacrux",   # Proteus is invalid for this region — Gacrux: warm, grounded
        "style": "Speak with warm, approachable friendliness — grounded and reassuring. "
                 "Slightly cheerful. The wisest friend who makes every problem feel solvable.",
    },
    "ganesha": {
        "voice": "Gacrux",
        "style": "Speak with warm, approachable friendliness — grounded and reassuring. "
                 "Slightly cheerful. The wisest friend who makes every problem feel solvable.",
    },
    "vishnu": {
        "voice": "Orus",
        "style": "Speak with majestic, unhurried calm — deep, steady, infinitely patient. "
                 "The voice of the cosmic preserver, vast and eternal.",
    },
}
_GEMINI_DEFAULT_CFG = {
    "voice": "Puck",
    "style": "Speak with divine warmth and calm authority — clear, natural, and serene.",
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
    "krishna": {"pitch": -1.5, "rate": 0.88, "female": False},
    "shiva":   {"pitch": -5.0, "rate": 0.80, "female": False},
    "vishnu":  {"pitch": -3.0, "rate": 0.86, "female": False},
    "rama":    {"pitch": -1.0, "rate": 0.92, "female": False},
    "devi":    {"pitch":  2.0, "rate": 0.88, "female": True},
    "hanuman": {"pitch":  0.0, "rate": 0.96, "female": False},
    "ganesh":  {"pitch": -1.0, "rate": 0.90, "female": False},
    "ganesha": {"pitch": -1.0, "rate": 0.90, "female": False},
}
_DEFAULT_VOICE_CFG = {"pitch": -1.5, "rate": 0.90, "female": False}

# Romanized Hindi word-list reused by both TTS and prompt-test language detection.
# _HINDI_ROMAN_WORDS_TTS is now loaded from app/config_data/hindi_roman_words.json
# (defined above near the router declaration)


class TTSRequest(BaseModel):
    text: str
    language: str = "en"
    god: Optional[str] = None


@router.post("/tts")
async def text_to_speech(req: TTSRequest) -> Response:
    """Synthesise speech via Gemini 2.5 Flash TTS with per-deity voice styling.

    Uses generate_content_stream so the browser can start playing audio while
    Gemini is still generating — dramatically cuts perceived latency.
    Returns a streaming WAV response (24 kHz 16-bit mono).
    """
    import re  # noqa: PLC0415
    import struct  # noqa: PLC0415

    # ── 1. Clean text ──────────────────────────────────────────────────────
    # Drop blockquote lines (Sanskrit verses) — long & mispronounced.
    lines = req.text.splitlines()
    prose = "\n".join(ln for ln in lines if not ln.lstrip().startswith(">"))
    clean = re.sub(r"\*\*(.+?)\*\*", r"\1", prose)
    clean = re.sub(r"[*_`#>\[\]]", "", clean)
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
    _GOD_ALIASES = {"ganesha": "ganesh", "durga": "devi", "parvati": "devi"}
    deity_key = _GOD_ALIASES.get(deity_key, deity_key)
    deity_cfg = _GEMINI_DEITY_CFG.get(deity_key, _GEMINI_DEFAULT_CFG)

    style_instruction = deity_cfg["style"]
    _req_lang = req.language if req.language != "hi-en" else "hi"
    if _req_lang in ("hi", "sa"):
        style_instruction += " Speak in the language of the text."
    styled_text = f"{style_instruction}\n\nSay the following:\n{clean}"

    # ── 2. Stream PCM from Gemini TTS ──────────────────────────────────────
    # Pull the first PCM chunk before creating StreamingResponse so we can
    # return a real 503 if the voice name / API call is invalid. The try/except
    # around StreamingResponse() won't catch generator-internal exceptions.
    from google import genai          # noqa: PLC0415
    from google.genai import types as _gtypes  # noqa: PLC0415
    from app.config import get_settings  # noqa: PLC0415
    import queue as _queue  # noqa: PLC0415
    import threading  # noqa: PLC0415

    _settings = get_settings()
    _gai = genai.Client(vertexai=True, project=_settings.google_cloud_project, location="us-central1")

    _q: _queue.Queue = _queue.Queue()
    _DONE = object()

    def _producer():
        try:
            for _chunk in _gai.models.generate_content_stream(
                model="gemini-2.5-flash-preview-tts",
                contents=styled_text,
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

    async def _stream_remaining() -> AsyncGenerator[bytes, None]:
        yield _wav_header()
        yield _first
        while True:
            _item = await _loop.run_in_executor(None, _q.get)
            if _item is _DONE:
                break
            if isinstance(_item, Exception):
                logger.warning("gemini_tts_stream_error", error=str(_item), deity=deity_key)
                break
            yield _item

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
    god: Optional[str] = None         # narrow retrieval to a specific deity
    profile_id: Optional[str] = None
    system_prompt_override: Optional[str] = None
    augmented_query_template_override: Optional[str] = None
    greeting_template_override: Optional[str] = None
    voice_mode: bool = False           # when True, prepend a spoken-word instruction so
                                       # Gemini replies in 2-3 short conversational sentences
                                       # with no markdown — suitable for TTS read-back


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
    from app.dependencies import get_chat_history_service, get_llm_service, get_retrieval_service  # noqa: PLC0415

    retrieval_svc = get_retrieval_service()
    llm_svc = get_llm_service()
    history_svc = get_chat_history_service() if req.session_id else None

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

        try:
            chunks = await retrieval_svc.retrieve(req.query, god=req.god)
        except Exception as exc:
            logger.warning("prompt_test_retrieval_failed", error=str(exc), god=req.god)
            chunks = []

        yield f"data: {_json.dumps({'type': 'sources', 'count': len(chunks)})}\n\n"

        full_response: list[str] = []
        detected_lang: str = effective_language  # updated below after response
        try:
            async for token in llm_svc.generate_stream(
                query=req.query,
                context_chunks=chunks,
                history=history,
                language=effective_language,
                system_prompt_override=effective_system_override,
                augmented_query_template_override=req.augmented_query_template_override,
                greeting_template_override=req.greeting_template_override,
            ):
                full_response.append(token)
                yield f"data: {_json.dumps({'type': 'token', 'content': token})}\n\n"

            yield f"data: {_json.dumps({'type': 'done'})}\n\n"

            answer = "".join(full_response)

            # Save history FIRST — before suggestions — so that if the user
            # sends a follow-up immediately after receiving 'done', the next
            # request already finds the saved context in Firestore.
            if history_svc and req.session_id:
                await history_svc.add_message(req.session_id, "user", req.query)
                await history_svc.add_message(req.session_id, "assistant", answer)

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
                suggestions = await llm_svc.generate_suggestions(req.query, answer, effective_language)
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
    await db.collection("ingestion_jobs").document(job_id).set(patch, merge=True)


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

    await _update_job(db, job_id, {
        "job_id": job_id, "type": "bulk_upload", "status": "processing",
        "total_files": len(parsed_files), "completed_files": 0,
        "files": [
            {"filename": p["filename"], "god": p["god"], "book": p["book"],
             "language": p["language"], "status": "queued"} for p in parsed_files
        ],
        "create_backup": create_backup, "sync_remote_config": sync_remote_config,
        "initiated_by": actor, "created_at": datetime.now(timezone.utc),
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
                            "doc_id", "==", doc_id
                        ).where("language", "==", p["language"]).get()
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
    q = db.collection("chunks").where("doc_id", "==", doc_id)
    if language:
        q = q.where("language", "==", language)
    chunks = await q.get()
    for c in chunks:
        await c.reference.delete()

    doc_q = db.collection("documents").where("metadata.god", "==", god.lower()).where("metadata.book", "==", book.lower())
    if language:
        doc_q = doc_q.where("language", "==", language)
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
