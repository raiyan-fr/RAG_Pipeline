# app/services/api_key_service.py
#
# API key CRUD — shared by the CLI bootstrap script and the admin panel HTTP endpoint.
#
# Security model:
#   Raw key is generated with secrets.token_urlsafe(32), prefixed "hhai_".
#   SHA-256 hash of the raw key is the Firestore document ID.
#   Raw key is returned ONCE at creation and never stored anywhere.
#   Revocation sets active=False (key doc is NOT deleted, for audit trail).
#
# create_api_key(): generates raw key, stores hash + metadata, returns raw_key once.
# list_api_keys(): returns key_hash_preview (first 8 chars) — not the full hash.
# revoke_api_key(key_hash_preview): matches by prefix, sets active=False.
# reactivate_api_key(key_hash_preview): re-enables a revoked key.
#
# auth.py's APIKeyMiddleware uses the same _hash_key() function for lookup.

"""Shared API key service — used by both the CLI bootstrap script and
the admin-panel HTTP endpoint so the logic never drifts.

Schema of a document in the `api_keys` Firestore collection:
    {
      "name":         str,                # human label, e.g. "team-admin-panel"
      "active":       bool,               # enable/disable without deleting
      "created_at":   datetime,
      "created_by":   str,                # "cli" or API key name that generated it
      "expires_at":   datetime | None,    # optional auto-expiry
      "revoked_at":   datetime | None,    # set when an admin revokes
      "revoked_by":   str | None,         # who revoked it
    }

The Firestore document ID is SHA-256(raw_key). We never store the raw key.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timezone
from typing import Any

from google.cloud.firestore_v1 import AsyncClient

from app.utils.logging import get_logger

logger = get_logger(__name__)


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


async def find_usable_key(db: AsyncClient, raw_key: str) -> dict[str, Any] | None:
    """The one key check every caller uses (HTTP middleware, WebSocket auth
    frame, admin identity): the key exists, is active, and is not past
    expires_at. Returns the key doc, or None. Kept in one place because three
    hand-copied lookups drifted (none of them checked expires_at)."""
    doc = await db.collection("api_keys").document(_hash_key(raw_key)).get()
    data = (doc.to_dict() or {}) if doc.exists else {}
    expires = data.get("expires_at")
    if not data.get("active") or (expires and expires <= datetime.now(timezone.utc)):
        return None
    return data


def _generate_raw_key() -> str:
    # 32 bytes of entropy → ~43 chars of url-safe base64. Prefix makes keys
    # recognizable in logs and prevents accidental paste of other tokens.
    return "hhai_" + secrets.token_urlsafe(32)


async def create_api_key(
    db: AsyncClient,
    name: str,
    created_by: str = "cli",
    expires_at: datetime | None = None,
    role: str | None = None,
) -> dict[str, Any]:
    """Generate a new API key and persist its hash.

    Returns a dict with `raw_key` (show ONCE to the admin, then discard) plus
    the metadata that was persisted. The raw key is never stored anywhere.

    role: None = full access (every key so far). "partner" [RG-H180] = the outside
    team's read-only key (auth.partner_may lists what it can call).
    """
    raw_key = _generate_raw_key()
    key_hash = _hash_key(raw_key)

    now = datetime.now(timezone.utc)
    record = {
        "name": name,
        "active": True,
        "created_at": now,
        "created_by": created_by,
        "expires_at": expires_at,
        "revoked_at": None,
        "revoked_by": None,
        **({"role": role} if role else {}),
    }
    await db.collection("api_keys").document(key_hash).set(record)
    logger.info("api_key_created", name=name, created_by=created_by)

    return {
        "raw_key": raw_key,
        "key_hash": key_hash,
        "name": name,
        "created_at": now.isoformat(),
        "created_by": created_by,
        "expires_at": expires_at.isoformat() if expires_at else None,
    }


async def list_api_keys(db: AsyncClient) -> list[dict[str, Any]]:
    """List all API key metadata. Does NOT include raw keys or hashes in output
    beyond the first 8 chars of the hash (enough to identify a key in UI)."""
    docs = await db.collection("api_keys").order_by(
        "created_at", direction="DESCENDING"
    ).get()

    results: list[dict[str, Any]] = []
    for d in docs:
        data = d.to_dict() or {}
        results.append({
            "key_hash_preview": d.id[:8],  # enough to identify, not reverse
            "name": data.get("name", ""),
            "active": bool(data.get("active", False)),
            "created_at": _iso(data.get("created_at")),
            "created_by": data.get("created_by", ""),
            "expires_at": _iso(data.get("expires_at")),
            "revoked_at": _iso(data.get("revoked_at")),
            "revoked_by": data.get("revoked_by"),
        })
    return results


async def revoke_api_key(
    db: AsyncClient,
    key_hash_preview: str,
    revoked_by: str,
) -> dict[str, Any]:
    """Revoke a key by the first 8 chars of its hash (the preview shown in UI).

    Raises ValueError if preview doesn't match exactly one key.
    """
    # Fetch all keys and match by preview — collection is small (dozens, not millions)
    docs = await db.collection("api_keys").get()
    matches = [d for d in docs if d.id.startswith(key_hash_preview)]
    if not matches:
        raise ValueError(f"No API key found with hash prefix {key_hash_preview}")
    if len(matches) > 1:
        raise ValueError(f"Multiple keys match prefix {key_hash_preview} — use longer prefix")

    target = matches[0]
    now = datetime.now(timezone.utc)
    await target.reference.update({
        "active": False,
        "revoked_at": now,
        "revoked_by": revoked_by,
    })
    logger.info("api_key_revoked", name=(target.to_dict() or {}).get("name"), revoked_by=revoked_by)
    return {"status": "revoked", "key_hash_preview": target.id[:8], "revoked_at": now.isoformat()}


async def reactivate_api_key(
    db: AsyncClient,
    key_hash_preview: str,
    reactivated_by: str,
) -> dict[str, Any]:
    """Re-enable a previously revoked key."""
    docs = await db.collection("api_keys").get()
    matches = [d for d in docs if d.id.startswith(key_hash_preview)]
    if not matches:
        raise ValueError(f"No API key found with hash prefix {key_hash_preview}")
    if len(matches) > 1:
        raise ValueError(f"Multiple keys match prefix {key_hash_preview}")

    target = matches[0]
    await target.reference.update({
        "active": True,
        "revoked_at": None,
        "revoked_by": None,
    })
    logger.info("api_key_reactivated", name=(target.to_dict() or {}).get("name"), by=reactivated_by)
    return {"status": "reactivated", "key_hash_preview": target.id[:8]}


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)
