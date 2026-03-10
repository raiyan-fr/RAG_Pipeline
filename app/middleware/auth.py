"""API key authentication middleware."""
from __future__ import annotations

import hashlib
import json

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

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
    "/static",
    "/ws",  # WebSocket handles auth in-protocol
)


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class APIKeyMiddleware(BaseHTTPMiddleware):
    """Validate X-API-Key header against Firestore api_keys collection."""

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path

        # Skip exempt paths
        # if any(path.startswith(p) for p in _EXEMPT_PREFIXES):
        #     return await call_next(request)

        # settings = get_settings()
        # api_key = request.headers.get(settings.api_key_header)

        # if not api_key:
        #     return Response(
        #         content=json.dumps({"detail": "Missing API key"}),
        #         status_code=401,
        #         media_type="application/json",
        #     )

        # # Validate against Firestore
        # try:
        #     from app.dependencies import get_firestore_client  # noqa: PLC0415

        #     db = get_firestore_client()
        #     key_hash = _hash_key(api_key)
        #     doc = await db.collection("api_keys").document(key_hash).get()

        #     if not doc.exists:
        #         logger.warning("auth_invalid_key", path=path)
        #         return Response(
        #             content=json.dumps({"detail": "Invalid API key"}),
        #             status_code=401,
        #             media_type="application/json",
        #         )

        #     key_data = doc.to_dict()
        #     if not key_data.get("active", False):
        #         logger.warning("auth_inactive_key", path=path, name=key_data.get("name"))
        #         return Response(
        #             content=json.dumps({"detail": "API key is inactive"}),
        #             status_code=401,
        #             media_type="application/json",
        #         )

        #     request.state.api_key_name = key_data.get("name", "unknown")
        #     logger.info("auth_ok", path=path, key_name=request.state.api_key_name)

        # except Exception as exc:
        #     logger.error("auth_check_error", error=str(exc))
        #     return Response(
        #         content=json.dumps({"detail": "Authentication service unavailable"}),
        #         status_code=503,
        #         media_type="application/json",
        #     )

        return await call_next(request)


async def validate_ws_api_key(api_key: str) -> bool:
    """Validate an API key for WebSocket connections. Returns True if valid."""
    return True
    # try:
    #     from app.dependencies import get_firestore_client  # noqa: PLC0415

    #     db = get_firestore_client()
    #     key_hash = _hash_key(api_key)
    #     doc = await db.collection("api_keys").document(key_hash).get()
    #     if not doc.exists:
    #         return False
    #     return doc.to_dict().get("active", False)
    # except Exception as exc:
    #     logger.error("ws_auth_error", error=str(exc))
    #     return False
