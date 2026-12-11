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

import re

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.config import get_settings
from app.services import api_key_service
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

        # Validate against Firestore (one shared rule: exists, active, not expired)
        try:
            from app.dependencies import get_firestore_client  # noqa: PLC0415

            key_data = await api_key_service.find_usable_key(get_firestore_client(), api_key)
            if key_data is None:
                logger.warning("auth_rejected_key", path=path)
                return JSONResponse(
                    {"detail": "Invalid, inactive or expired API key"}, status_code=401
                )

            request.state.api_key_name = key_data.get("name", "unknown")
            if key_data.get("role") == "partner" and not partner_may(request.method, path):
                logger.warning("partner_key_denied", path=path, method=request.method,
                               key_name=request.state.api_key_name)
                return JSONResponse({"detail": "Not allowed for a partner key"}, status_code=403)
            logger.info("auth_ok", path=path, key_name=request.state.api_key_name)

        except Exception as exc:
            logger.error("auth_check_error", error=str(exc))
            return JSONResponse(
                {"detail": "Authentication service unavailable"},
                status_code=503,
            )

        return await call_next(request)


# [R-C83] `developer` = outside partner login: the TEST side of the prompt page
# only. Deny by default, so a new admin route is closed to developers until it is
# added here. What changes what users get is never here: the live prompt pointers,
# live switches, personas, mappings, live model, team, keys, user data.
_DEV_ALLOWED = [(m, re.compile(p)) for m, p in (
    ("GET", r"/admin/api/(whoami|profiles(/[^/]+)?|chat-settings|chat-models|chat-model"
            r"|deity-personas(/[^/]+)?|deity-mappings|hindi-roman-words|language-neutral-words"
            r"|voice-profiles|scriptures|jobs/[^/]+)"),  # no analytics: overview carries users' messages (R-H84)
    ("POST", r"/admin/api/(auth/logout|profiles/test|tts"
             r"|profiles/(?!production$|festival$)[^/]+(/toggle)?)"),
    ("PUT", r"/admin/api/chat-settings"),  # handler refuses scope=live for developers
)]


def developer_may(method: str, path: str) -> bool:
    return any(m == method and p.fullmatch(path) for m, p in _DEV_ALLOWED)


# [RG-H180] `partner` API key = the outside team's engine reading our data: READ only, deny
# by default. Scripture passages, prompts, personas + practice maps (the panel already shows
# them to their developer login), switches, and quality numbers. Never user data or a write.
_PARTNER_ALLOWED = re.compile(
    r"/admin/api/(profiles(/[^/]+)?|chat-settings|deity-personas(/[^/]+)?|deity-mappings|scriptures"
    r"|partner/(passages|quality))")


def partner_may(method: str, path: str) -> bool:
    # Owner 11 Dec: plus the Astro screen's chart for birth details they type in. The route forces
    # a partner key onto a test id (astro_chart.PARTNER_UID), so it never reaches a user's chart.
    return ((method == "GET" and bool(_PARTNER_ALLOWED.fullmatch(path)))
            or (method == "POST" and path == "/admin/api/astro/chart"))


class RoleGateMiddleware(BaseHTTPMiddleware):
    """403 for a developer session outside _DEV_ALLOWED. Runs whether or not the
    API-key check is on. super_admin sessions and API keys pass untouched."""

    async def dispatch(self, request: Request, call_next) -> Response:
        sess_token = (request.headers.get("X-Admin-Session") or "").strip()
        if sess_token and not developer_may(request.method, request.url.path):
            try:
                from app.dependencies import get_firestore_client  # noqa: PLC0415
                from app.services import admin_session_service  # noqa: PLC0415

                sess = await admin_session_service.validate_session(get_firestore_client(), sess_token)
            except Exception as exc:
                logger.error("role_gate_session_error", error=str(exc))
                return JSONResponse({"detail": "Authentication service unavailable"}, status_code=503)
            if sess and sess.get("role") == "developer":
                logger.warning("role_gate_denied", path=request.url.path, method=request.method,
                               email=sess.get("email"))
                return JSONResponse({"detail": "Not allowed for a developer login"}, status_code=403)
        return await call_next(request)


async def validate_ws_api_key(api_key: str) -> bool:
    """Validate an API key for WebSocket connections. Returns True if valid."""
    settings = get_settings()
    if not settings.enforce_api_keys:
        return True

    try:
        from app.dependencies import get_firestore_client  # noqa: PLC0415

        key = await api_key_service.find_usable_key(get_firestore_client(), api_key)
        # [RG-H180] a partner key reads data; it never chats (any uid, on our bill).
        return key is not None and key.get("role") != "partner"
    except Exception as exc:
        logger.error("ws_auth_error", error=str(exc))
        return False
