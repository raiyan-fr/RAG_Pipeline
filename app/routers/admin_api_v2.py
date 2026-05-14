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

# import asyncio
import json as _json
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Optional

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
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

    async def _stream() -> AsyncGenerator[str, None]:
        # Load history for multi-turn context
        history = await history_svc.get_history(req.session_id) if history_svc else []

        try:
            chunks = await retrieval_svc.retrieve(req.query, god=req.god)
        except Exception as exc:
            logger.warning("prompt_test_retrieval_failed", error=str(exc), god=req.god)
            chunks = []

        yield f"data: {_json.dumps({'type': 'sources', 'count': len(chunks)})}\n\n"

        full_response: list[str] = []
        try:
            async for token in llm_svc.generate_stream(
                query=req.query,
                context_chunks=chunks,
                history=history,
                language=req.language,
                system_prompt_override=req.system_prompt_override,
                augmented_query_template_override=req.augmented_query_template_override,
                greeting_template_override=req.greeting_template_override,
            ):
                full_response.append(token)
                yield f"data: {_json.dumps({'type': 'token', 'content': token})}\n\n"

            yield f"data: {_json.dumps({'type': 'done'})}\n\n"

            answer = "".join(full_response)

            # Suggested follow-up queries
            try:
                suggestions = await llm_svc.generate_suggestions(req.query, answer, req.language)
                if suggestions:
                    yield f"data: {_json.dumps({'type': 'suggestions', 'suggestions': suggestions})}\n\n"
            except Exception as exc:
                logger.warning("prompt_test_suggestions_failed", error=str(exc))

            # Persist conversation turn so the next message sees this context
            if history_svc and req.session_id:
                await history_svc.add_message(req.session_id, "user", req.query)
                await history_svc.add_message(req.session_id, "assistant", answer)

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
