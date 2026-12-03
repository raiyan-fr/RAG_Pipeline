"""R-H1/R-H3: an API key past its expires_at must stop working everywhere.

create_api_key() stores expires_at, but the three places that check a key
(HTTP middleware, WebSocket auth frame, admin identity) only looked at
`active`, so an expired key kept full access.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.middleware import auth

_NOW = datetime.now(timezone.utc)
EXPIRED = {"name": "old", "active": True, "expires_at": _NOW - timedelta(days=1)}
FUTURE = {"name": "vendor", "active": True, "expires_at": _NOW + timedelta(days=30)}
NO_EXPIRY = {"name": "prod-server-forwarder", "active": True, "expires_at": None}


def _db(data: dict | None) -> MagicMock:
    doc = MagicMock(exists=data is not None)
    doc.to_dict.return_value = data
    db = MagicMock()
    db.collection.return_value.document.return_value.get = AsyncMock(return_value=doc)
    return db


_ENFORCED = SimpleNamespace(enforce_api_keys=True, api_key_header="X-API-Key")


@pytest.mark.asyncio
@pytest.mark.parametrize("data,ok", [(EXPIRED, False), (FUTURE, True), (NO_EXPIRY, True)])
async def test_websocket_key(data, ok):
    with patch.object(auth, "get_settings", return_value=_ENFORCED), \
         patch("app.dependencies.get_firestore_client", return_value=_db(data)):
        assert await auth.validate_ws_api_key("hhai_x") is ok


@pytest.mark.parametrize("data,status", [(EXPIRED, 401), (NO_EXPIRY, 200)])
def test_http_middleware_key(data, status):
    app = FastAPI()
    app.add_middleware(auth.APIKeyMiddleware)
    app.get("/admin/api/thing")(lambda: {"ok": True})
    with patch.object(auth, "get_settings", return_value=_ENFORCED), \
         patch("app.dependencies.get_firestore_client", return_value=_db(data)):
        resp = TestClient(app).get("/admin/api/thing", headers={"X-API-Key": "hhai_x"})
    assert resp.status_code == status


@pytest.mark.asyncio
@pytest.mark.parametrize("data,ok", [(EXPIRED, False), (NO_EXPIRY, True)])
async def test_admin_identity_key(data, ok):
    from app.routers import admin_api_v2

    request = MagicMock()
    request.headers = {"X-API-Key": "hhai_x"}
    with patch.object(admin_api_v2, "get_firestore_client", return_value=_db(data)):
        if ok:
            assert (await admin_api_v2._resolve_identity(request))["kind"] == "api_key"
        else:
            with pytest.raises(HTTPException):
                await admin_api_v2._resolve_identity(request)
