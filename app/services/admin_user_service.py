"""Admin user service — email/password auth skeleton.

WHAT'S REAL:
  - Password hashing (bcrypt) and verification are real. If a password is set
    via create_user/update_password, it's properly hashed and stored.
  - Role model (super_admin / client_admin / developer) is real.
  - whoami identity is resolved from either the API key name OR the logged-in
    admin user, so the Settings page can show a proper identity.

WHAT'S SKELETON (returns mock-like empty structures so frontend can render):
  - Email invite flow — no email is sent; create_user just inserts the record.
  - Password reset tokens — not implemented; admins change passwords directly.
  - Multi-tenancy (client_id scoping of data) — stored on the user record but
    not yet enforced at the endpoint level. Every super_admin and client_admin
    currently sees all data. TODO markers in place.

Firestore collection `admin_users/{user_id}`:
  {
    "user_id":       str (doc id; same as record),
    "email":         str (lowercase),
    "name":          str,
    "role":          "super_admin" | "client_admin" | "developer",
    "client_id":     str | null (null for super_admins; required for others once you have clients),
    "password_hash": str (bcrypt),
    "active":        bool,
    "created_at":    datetime,
    "created_by":    str,
    "last_login_at": datetime | null,
  }
"""
from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from google.cloud.firestore_v1 import AsyncClient
from google.cloud.firestore_v1 import FieldFilter

from app.utils.logging import get_logger

logger = get_logger(__name__)


ROLES = ("super_admin", "client_admin", "developer")
COLLECTION = "admin_users"


# ── Password hashing ─────────────────────────────────────────────────────────

def _hash_password(password: str) -> str:
    """Bcrypt hash. Falls back to passlib CryptContext if bcrypt import fails."""
    try:
        import bcrypt  # noqa: PLC0415
        return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    except ImportError:
        # If bcrypt isn't installed, fail loudly rather than silently using a weaker algo
        raise RuntimeError(
            "bcrypt is required for admin auth. Add 'bcrypt>=4.0.0' to requirements.txt"
        )


def _verify_password(password: str, password_hash: str) -> bool:
    try:
        import bcrypt  # noqa: PLC0415
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except (ImportError, ValueError):
        return False


# ── CRUD ─────────────────────────────────────────────────────────────────────

async def create_user(
    db: AsyncClient,
    email: str,
    name: str,
    role: str,
    password: str,
    client_id: Optional[str] = None,
    created_by: str = "bootstrap",
) -> dict[str, Any]:
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    email = email.strip().lower()
    if not email or "@" not in email:
        raise ValueError("valid email required")
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")

    # Check for existing user with the same email
    existing = await db.collection(COLLECTION).where(filter=FieldFilter("email", "==", email)).limit(1).get()
    if existing:
        raise ValueError(f"user with email {email} already exists")

    user_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    record = {
        "user_id": user_id,
        "email": email,
        "name": name.strip() or email.split("@")[0],
        "role": role,
        "client_id": client_id,  # TODO: enforce client_id requirement for client_admin/developer
        "password_hash": _hash_password(password),
        "active": True,
        "created_at": now,
        "created_by": created_by,
        "last_login_at": None,
    }
    await db.collection(COLLECTION).document(user_id).set(record)
    logger.info("admin_user_created", email=email, role=role, created_by=created_by)
    return _to_public(record)


async def authenticate(db: AsyncClient, email: str, password: str) -> Optional[dict[str, Any]]:
    """Returns the public user record on success, None on failure. Updates last_login_at."""
    email = email.strip().lower()
    docs = await db.collection(COLLECTION).where(filter=FieldFilter("email", "==", email)).limit(1).get()
    if not docs:
        return None
    doc = docs[0]
    data = doc.to_dict() or {}
    if not data.get("active"):
        return None
    if not _verify_password(password, data.get("password_hash", "")):
        return None

    now = datetime.now(timezone.utc)
    await doc.reference.update({"last_login_at": now})
    data["last_login_at"] = now
    return _to_public(data)


async def list_users(db: AsyncClient, client_id: Optional[str] = None) -> list[dict[str, Any]]:
    """List all admin users. If client_id given, scoped to that client's team."""
    q = db.collection(COLLECTION)
    if client_id:
        q = q.where(filter=FieldFilter("client_id", "==", client_id))
    docs = await q.get()
    return [_to_public(d.to_dict() or {}) for d in docs]


async def get_user_by_email(db: AsyncClient, email: str) -> Optional[dict[str, Any]]:
    email = email.strip().lower()
    docs = await db.collection(COLLECTION).where(filter=FieldFilter("email", "==", email)).limit(1).get()
    if not docs:
        return None
    return _to_public(docs[0].to_dict() or {})


async def update_user(
    db: AsyncClient,
    user_id: str,
    *,
    name: Optional[str] = None,
    role: Optional[str] = None,
    active: Optional[bool] = None,
    client_id: Optional[str] = None,
) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    if name is not None:
        updates["name"] = name.strip()
    if role is not None:
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        updates["role"] = role
    if active is not None:
        updates["active"] = bool(active)
    if client_id is not None:
        updates["client_id"] = client_id or None
    if not updates:
        raise ValueError("nothing to update")
    await db.collection(COLLECTION).document(user_id).update(updates)
    doc = await db.collection(COLLECTION).document(user_id).get()
    return _to_public(doc.to_dict() or {})


async def set_password(db: AsyncClient, user_id: str, new_password: str) -> dict[str, Any]:
    if len(new_password) < 8:
        raise ValueError("password must be at least 8 characters")
    await db.collection(COLLECTION).document(user_id).update({
        "password_hash": _hash_password(new_password),
    })
    return {"status": "ok", "user_id": user_id}


async def delete_user(db: AsyncClient, user_id: str) -> dict[str, Any]:
    await db.collection(COLLECTION).document(user_id).delete()
    return {"status": "deleted", "user_id": user_id}


# ── Skeleton invite flow — currently just creates the user directly ─────────

async def invite_developer(
    db: AsyncClient,
    email: str, name: str, client_id: Optional[str], invited_by: str,
) -> dict[str, Any]:
    """SKELETON: In Tier 2/3 this will send an email with a signup link.
    For now, we create the user with a temporary random password and return it
    so the inviter can share it out-of-band. The developer should change it on
    first login (TODO: enforce on the frontend).
    """
    temp_password = secrets.token_urlsafe(12)
    user = await create_user(
        db=db, email=email, name=name, role="developer",
        password=temp_password, client_id=client_id, created_by=invited_by,
    )
    logger.info("developer_invited", email=email, by=invited_by)
    return {
        **user,
        "temp_password": temp_password,  # Shown ONCE in the admin panel
        "note": "Email delivery not yet implemented. Share temp_password out-of-band; user should change it on first login.",
    }


# ── Helpers ──────────────────────────────────────────────────────────────────

def _to_public(record: dict[str, Any]) -> dict[str, Any]:
    """Strip password_hash; ISO-format timestamps."""
    clean = {k: v for k, v in record.items() if k != "password_hash"}
    for k in ("created_at", "last_login_at"):
        v = clean.get(k)
        if isinstance(v, datetime):
            clean[k] = v.isoformat()
    return clean
