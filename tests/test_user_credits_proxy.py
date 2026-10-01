"""Panel → main-server user-credit proxy: super-admin only, forwards with the admin key."""
from __future__ import annotations

import pytest
from fastapi import HTTPException
from unittest.mock import AsyncMock, MagicMock, patch


@pytest.mark.asyncio
async def test_non_super_admin_is_refused_and_nothing_forwarded():
    from app.routers.admin_api_v2 import grant_user_credits, UserGrantRequest
    post = AsyncMock()
    with patch("app.routers.admin_api_v2._resolve_identity", AsyncMock(return_value={"role": "admin"})), \
         patch("app.routers.admin_api_v2._main_server_admin_post", post):
        with pytest.raises(HTTPException) as e:
            await grant_user_credits(UserGrantRequest(user="9898989898", messages=5), MagicMock())
    assert e.value.status_code == 403
    post.assert_not_called()


@pytest.mark.asyncio
async def test_super_admin_unlimited_forwards_to_server():
    from app.routers.admin_api_v2 import set_user_unlimited, UserUnlimitedRequest
    post = AsyncMock(return_value={"uid": "u1", "unlimited": True})
    with patch("app.routers.admin_api_v2._resolve_identity", AsyncMock(return_value={"role": "super_admin"})), \
         patch("app.routers.admin_api_v2._main_server_admin_post", post):
        res = await set_user_unlimited(UserUnlimitedRequest(user=" 9898989898 ", enabled=True), MagicMock())
    post.assert_awaited_once_with("/api/devot-coins/admin/unlimited", {"user": "9898989898", "enabled": True})
    assert res["unlimited"] is True
