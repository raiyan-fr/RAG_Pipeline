"""Admin session tokens.

Not JWT — opaque tokens stored in Firestore. Simpler for this scale,
and revocable (deleting the row kills the session immediately).

The token the client sees is SHA256-hashed before storage. Validation
re-hashes incoming tokens and looks up the doc.

Firestore collection `admin_sessions/{token_hash}`:
  {
    "user_id":      str,
    "email":        str,
    "role":         str,
    "created_at":   datetime,
    "expires_at":   datetime,
    "last_seen_at": datetime,
    "revoked":      bool,
  }

Clients send the raw token as the `X-Admin-Session` header. Both the
API key middleware AND admin session middleware can be active — if
either validates successfully, the request is allowed.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from google.cloud.firestore_v1 import AsyncClient
from google.cloud.firestore_v1 import FieldFilter

from app.utils.logging import get_logger

logger = get_logger(__name__)

COLLECTION = "admin_sessions"
DEFAULT_TTL_HOURS = 24 * 7  # one-week sessions


def _hash_token(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


async def create_session(
    db: AsyncClient, user: dict[str, Any], ttl_hours: int = DEFAULT_TTL_HOURS,
) -> dict[str, Any]:
    raw = "hhsess_" + secrets.token_urlsafe(32)
    tok_hash = _hash_token(raw)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=ttl_hours)

    await db.collection(COLLECTION).document(tok_hash).set({
        "user_id":      user["user_id"],
        "email":        user["email"],
        "role":         user["role"],
        "client_id":    user.get("client_id"),
        "name":         user.get("name"),
        "created_at":   now,
        "expires_at":   expires,
        "last_seen_at": now,
        "revoked":      False,
    })
    return {
        "session_token": raw,
        "expires_at": expires.isoformat(),
        "user": {k: user.get(k) for k in ("user_id", "email", "role", "name", "client_id")},
    }


async def validate_session(db: AsyncClient, raw_token: str) -> Optional[dict[str, Any]]:
    """Return user info if session is valid, else None."""
    if not raw_token:
        return None
    tok_hash = _hash_token(raw_token)
    doc = await db.collection(COLLECTION).document(tok_hash).get()
    if not doc.exists:
        return None
    data = doc.to_dict() or {}
    if data.get("revoked"):
        return None
    expires = data.get("expires_at")
    if expires and isinstance(expires, datetime) and expires < datetime.now(timezone.utc):
        return None

    # [R-H2] Follow the CURRENT user record, not the role stored at login: a
    # deleted or deactivated login stops at once, a role change applies at once.
    user_doc = await db.collection("admin_users").document(data["user_id"]).get()
    user = (user_doc.to_dict() or {}) if user_doc.exists else {}
    if not user.get("active"):
        return None

    # Touch last_seen (throttled to once per hour to avoid write storms)
    last_seen = data.get("last_seen_at")
    if (not last_seen or
            (isinstance(last_seen, datetime) and
             (datetime.now(timezone.utc) - last_seen) > timedelta(hours=1))):
        await doc.reference.update({"last_seen_at": datetime.now(timezone.utc)})

    return {
        "user_id":   data["user_id"],
        "email":     data["email"],
        "role":      user.get("role", data["role"]),
        "name":      data.get("name"),
        "client_id": data.get("client_id"),
    }


async def revoke_session(db: AsyncClient, raw_token: str) -> dict[str, Any]:
    tok_hash = _hash_token(raw_token)
    await db.collection(COLLECTION).document(tok_hash).update({"revoked": True})
    return {"status": "revoked"}


async def revoke_all_for_user(db: AsyncClient, user_id: str) -> dict[str, Any]:
    """Kill every active session for a user. Useful when role changes or user is deactivated."""
    docs = await db.collection(COLLECTION).where(filter=FieldFilter("user_id", "==", user_id)).where(filter=FieldFilter("revoked", "==", False)).get()
    for d in docs:
        await d.reference.update({"revoked": True})
    return {"status": "ok", "revoked_count": len(docs)}
