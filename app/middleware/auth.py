# app/middleware/auth.py
#
# API key authentication for HTTP and WebSocket connections.
#
# APIKeyMiddleware (HTTP):
#   Validates X-API-Key header against Firestore `api_keys` collection.
#   Raw key is SHA-256 hashed before lookup — raw key never stored.
#   Exempt paths: /health, /ready, /docs, /redoc, /openapi.json, /static, /ws
#   /ws is exempt because WebSocket handles auth in-protocol (two-frame protocol).
#   When ENFORCE_API_KEYS=false (default), middleware is a no-op.
#
# validate_ws_api_key(api_key) (WebSocket):
#   Called by chat.py during the auth frame validation step.
#   Same Firestore lookup; returns bool.

"""API key authentication middleware."""
from __future__ import annotations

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

        # GET-only public paths (e.g. Android reading deity media)
        if request.method == "GET" and any(path.startswith(p) for p in _EXEMPT_GET_PREFIXES):
            return await call_next(request)

        # If a session token is present, let the request through — _resolve_identity()
        # in the route handler validates it. We only enforce API key for non-session requests.
        if (request.headers.get("X-Admin-Session") or "").strip():
            return await call_next(request)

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

        return await api_key_service.find_usable_key(get_firestore_client(), api_key) is not None
    except Exception as exc:
        logger.error("ws_auth_error", error=str(exc))
        return False
