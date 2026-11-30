"""R-H2: a panel session follows the person's CURRENT user record.

The session doc stored the role at login and validate_session trusted it, so a
deactivated or demoted login kept its old access for up to 7 days (only DELETE
revoked sessions). validate_session now re-reads admin_users/{user_id}.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import admin_session_service as svc

_TOKEN = "hhsess_test"
_SESSION = {"user_id": "u1", "email": "vendor@example.com", "role": "super_admin",
            "name": "Vendor", "client_id": None, "revoked": False,
            "expires_at": datetime.now(timezone.utc) + timedelta(days=3),
            "last_seen_at": datetime.now(timezone.utc)}


def _db(user: dict | None) -> MagicMock:
    """admin_sessions/{hash} holds _SESSION; admin_users/u1 holds `user` (None = deleted)."""
    docs = {
        ("admin_sessions", svc._hash_token(_TOKEN)): _SESSION,
        ("admin_users", "u1"): user,
    }

    def collection(name):
        col = MagicMock()

        def document(doc_id):
            data = docs.get((name, doc_id))
            snap = MagicMock(exists=data is not None)
            snap.to_dict.return_value = data
            snap.reference.update = AsyncMock()
            ref = MagicMock()
            ref.get = AsyncMock(return_value=snap)
            return ref
        col.document.side_effect = document
        return col

    db = MagicMock()
    db.collection.side_effect = collection
    return db


@pytest.mark.asyncio
async def test_deactivated_user_session_stops_working():
    assert await svc.validate_session(_db({"role": "super_admin", "active": False}), _TOKEN) is None


@pytest.mark.asyncio
async def test_deleted_user_session_stops_working():
    assert await svc.validate_session(_db(None), _TOKEN) is None


@pytest.mark.asyncio
async def test_demoted_user_gets_the_new_role_at_once():
    sess = await svc.validate_session(_db({"role": "developer", "active": True}), _TOKEN)
    assert sess["role"] == "developer"


@pytest.mark.asyncio
async def test_active_user_session_is_unchanged():
    sess = await svc.validate_session(_db({"role": "super_admin", "active": True}), _TOKEN)
    assert sess == {"user_id": "u1", "email": "vendor@example.com", "role": "super_admin",
                    "name": "Vendor", "client_id": None}
