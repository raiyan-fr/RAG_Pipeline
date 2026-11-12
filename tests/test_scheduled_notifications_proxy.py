"""Panel → main-server scheduled-notification proxy: super-admin only, forwards with the admin key."""
from __future__ import annotations

import pytest
from fastapi import HTTPException
from unittest.mock import AsyncMock, MagicMock, patch

M = "app.routers.admin_api_v2"
SUPER = {"role": "super_admin", "email": "ops@harehare.in"}


@pytest.mark.asyncio
async def test_non_super_admin_cannot_schedule():
    from app.routers.admin_api_v2 import create_scheduled_notification, ScheduleSendRequest
    post = AsyncMock()
    with patch(f"{M}._resolve_identity", AsyncMock(return_value={"role": "admin"})), \
         patch(f"{M}._main_server_admin_post", post):
        with pytest.raises(HTTPException) as e:
            await create_scheduled_notification(
                ScheduleSendRequest(title="t", body="b", send_at="2026-12-01T10:00:00+05:30"), MagicMock())
    assert e.value.status_code == 403
    post.assert_not_called()


@pytest.mark.asyncio
async def test_schedule_forwards_everything_and_stamps_the_admin():
    from app.routers.admin_api_v2 import create_scheduled_notification, ScheduleSendRequest
    post = AsyncMock(return_value={"status": "ok", "id": "x"})
    rules = [{"field": "preferred_language", "op": "eq", "value": "hi"}]
    req = ScheduleSendRequest(
        title="Ekadashi", body="Aao", route="/app/chat", send_at="2026-12-01T10:00:00+05:30",
        repeat="weekly", ends_at="", audience=rules, test_uid="",
    )
    with patch(f"{M}._resolve_identity", AsyncMock(return_value=SUPER)), \
         patch(f"{M}._main_server_admin_post", post):
        res = await create_scheduled_notification(req, MagicMock())

    path, payload = post.await_args.args[:2]
    assert path == "/api/notifications/scheduled"
    assert payload["repeat"] == "weekly"
    assert payload["audience"] == rules
    assert payload["created_by"] == "ops@harehare.in"
    assert res["id"] == "x"


@pytest.mark.asyncio
async def test_list_and_cancel_and_preview_forward():
    from app.routers.admin_api_v2 import (
        list_scheduled_notifications, cancel_scheduled_notification,
        preview_notification_audience, AudiencePreviewBody,
    )
    get = AsyncMock(return_value={"items": []})
    post = AsyncMock(return_value={"status": "ok", "matched": 3, "with_devices": 2})
    with patch(f"{M}._resolve_identity", AsyncMock(return_value=SUPER)), \
         patch(f"{M}._main_server_admin_get", get), \
         patch(f"{M}._main_server_admin_post", post):
        await list_scheduled_notifications(MagicMock(), status="sent")
        await cancel_scheduled_notification("abc123", MagicMock())
        res = await preview_notification_audience(AudiencePreviewBody(audience=[]), MagicMock())

    get.assert_awaited_once_with("/api/notifications/scheduled", {"status": "sent", "limit": 100})
    assert post.await_args_list[0].args[0] == "/api/notifications/scheduled/abc123/cancel"
    assert post.await_args_list[1].args[0] == "/api/notifications/audience/preview"
    assert res["matched"] == 3


@pytest.mark.asyncio
async def test_cancel_refuses_a_path_like_id():
    """The id goes into the server URL; a slash would let the panel hit another route."""
    from app.routers.admin_api_v2 import cancel_scheduled_notification
    post = AsyncMock()
    with patch(f"{M}._resolve_identity", AsyncMock(return_value=SUPER)), \
         patch(f"{M}._main_server_admin_post", post):
        with pytest.raises(HTTPException) as e:
            await cancel_scheduled_notification("../broadcast-custom", MagicMock())
    assert e.value.status_code == 400
    post.assert_not_called()


@pytest.mark.asyncio
async def test_manual_broadcast_forwards_audience():
    from app.routers.admin_api_v2 import send_notification_broadcast, BroadcastSendRequest
    rules = [{"field": "credits", "op": "lt", "value": "5"}]
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"sent": 4}
    client = MagicMock()
    client.post = AsyncMock(return_value=resp)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    with patch(f"{M}._resolve_identity", AsyncMock(return_value=SUPER)), \
         patch(f"{M}.httpx.AsyncClient", return_value=client), \
         patch(f"{M}.get_firestore_client", MagicMock()), \
         patch.dict("os.environ", {"MAIN_SERVER_URL": "https://s", "MAIN_SERVER_ADMIN_SECRET": "k"}):
        await send_notification_broadcast(
            BroadcastSendRequest(title="t", body="b", audience=rules), MagicMock())
    assert client.post.await_args.kwargs["json"]["audience"] == rules


@pytest.mark.asyncio
async def test_cancel_accepts_seeded_calendar_ids():
    from app.routers.admin_api_v2 import cancel_scheduled_notification
    post = AsyncMock(return_value={"status": "ok"})
    with patch(f"{M}._resolve_identity", AsyncMock(return_value=SUPER)), \
         patch(f"{M}._main_server_admin_post", post):
        await cancel_scheduled_notification("2026-08-26T1900", MagicMock())
    assert post.await_args.args[0] == "/api/notifications/scheduled/2026-08-26T1900/cancel"
