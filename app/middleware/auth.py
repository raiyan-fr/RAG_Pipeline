# app/middleware/auth.py
#
# API key authentication for HTTP and WebSocket connections.
#
# APIKeyMiddleware (HTTP):
#   Validates X-API-Key header against Firestore `api_keys` collection.
#   Raw key is SHA-256 hashed before lookup — raw key never stored.
#   Exempt paths: /health, /ready, /docs, /redoc, /openapi.json, /static, /ws
#   (+ GET of deity media and the admin panel bundle).
#   /ws is exempt because WebSocket handles auth in-protocol (two-frame protocol).
#   A valid X-Admin-Session (checked here) is accepted in place of a key.
#   When ENFORCE_API_KEYS=false (default), middleware is a no-op.
#
# validate_ws_api_key(api_key) (WebSocket):
#   Called by chat.py during the auth frame validation step.
#   Same Firestore lookup; returns bool.

"""API key authentication middleware."""
from __future__ import annotations

import hashlib

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.config import get_settings
from app.utils.logging import get_logger

logger = get_logger(__name__)

# Paths that bypass API key auth
_EXEMPT_PREFIXES = (
    "/health",
    "/ready",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/static",           # must stay — serves the admin UI itself unauthenticated
    "/ws",  # WebSocket handles auth in-protocol
    "/admin/api/auth/login",   # login must be reachable before a key exists
    "/admin/api/auth/logout",  # logout must work even with an expired/invalid key
)

# GET-only paths that are public (Android app reads deity media without an API key)
_EXEMPT_GET_PREFIXES = (
    "/admin/api/deity-media",
    # Admin panel bundle (StaticFiles mounted at "/") — the login page must load
    # before anyone has a key. These are the top-level entries of static/.
    "/assets/",
    "/bgMusic/",
    "/deity_media/",
    "/index.html",
    "/favicon",
    "/apple-touch-icon",
)


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class APIKeyMiddleware(BaseHTTPMiddleware):
    """Validate X-API-Key header against Firestore api_keys collection."""

    async def dispatch(self, request: Request, call_next) -> Response:
        settings = get_settings()
        if not settings.enforce_api_keys:
            return await call_next(request)

        path = request.url.path

        # Skip exempt paths
        if any(path.startswith(p) for p in _EXEMPT_PREFIXES):
            return await call_next(request)

        # GET-only public paths (deity media, admin panel bundle incl. "/")
        if request.method == "GET" and (
            path == "/" or any(path.startswith(p) for p in _EXEMPT_GET_PREFIXES)
        ):
            return await call_next(request)

        # Admin session: validated HERE, not just checked for presence — most
        # admin routes never call _resolve_identity(), so a bare non-empty header
        # used to be a full bypass. Invalid session falls through to the key check.
        sess_token = (request.headers.get("X-Admin-Session") or "").strip()
        if sess_token:
            try:
                from app.dependencies import get_firestore_client  # noqa: PLC0415
                from app.services import admin_session_service  # noqa: PLC0415

                if await admin_session_service.validate_session(get_firestore_client(), sess_token):
                    return await call_next(request)
            except Exception as exc:
                logger.error("auth_session_check_error", error=str(exc))
                return JSONResponse(
                    {"detail": "Authentication service unavailable"},
                    status_code=503,
                )

        api_key = (request.headers.get(settings.api_key_header) or "").strip()
        if not api_key:
            return JSONResponse({"detail": "Missing API key"}, status_code=401)

        # Validate against Firestore
        try:
            from app.dependencies import get_firestore_client  # noqa: PLC0415

            db = get_firestore_client()
            key_hash = _hash_key(api_key)
            doc = await db.collection("api_keys").document(key_hash).get()

            if not doc.exists:
                logger.warning("auth_invalid_key", path=path)
                return JSONResponse({"detail": "Invalid API key"}, status_code=401)

            key_data = doc.to_dict() or {}
            if not key_data.get("active", False):
                logger.warning(
                    "auth_inactive_key",
                    path=path,
                    name=key_data.get("name"),
                )
                return JSONResponse({"detail": "API key is inactive"}, status_code=401)

            request.state.api_key_name = key_data.get("name", "unknown")
            logger.info("auth_ok", path=path, key_name=request.state.api_key_name)

        except Exception as exc:
            logger.error("auth_check_error", error=str(exc))
            return JSONResponse(
                {"detail": "Authentication service unavailable"},
                status_code=503,
            )

        return await call_next(request)


async def validate_ws_api_key(api_key: str) -> bool:
    """Validate an API key for WebSocket connections. Returns True if valid."""
    settings = get_settings()
    if not settings.enforce_api_keys:
        return True

    try:
        from app.dependencies import get_firestore_client  # noqa: PLC0415

        db = get_firestore_client()
        key_hash = _hash_key(api_key)
        doc = await db.collection("api_keys").document(key_hash).get()
        if not doc.exists:
            return False
        return bool((doc.to_dict() or {}).get("active", False))
    except Exception as exc:
        logger.error("ws_auth_error", error=str(exc))
        return False
