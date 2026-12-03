"""R-C83: a `developer` panel login (the outside RAG team) gets the TEST side only.

Before this, roles were stored but not checked: a developer could PATCH its own
role to super_admin, reset any password, mint super_admin API keys and switch
the live prompt. Now a developer session is denied by default; it may read the
prompt pages, save draft prompts that are not live, run the test chat and flip
TEST-scope switches. super_admin logins and API keys are unchanged.
"""
from __future__ import annotations

import importlib
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

_DEV = {"user_id": "v1", "email": "vendor@example.com", "role": "developer",
        "name": "Vendor", "client_id": None}
_SUPER = {**_DEV, "user_id": "o1", "email": "owner@example.com", "role": "super_admin"}
_LIVE_PROFILE = "live-v26"


@contextmanager
def _client(session_user: dict | None, *, enforce_keys: bool = True):
    async def _noop(): pass

    settings = MagicMock(google_cloud_project="test-proj", gcs_deity_media_bucket="b",
                         enforce_api_keys=enforce_keys, api_key_header="X-API-Key",
                         log_level="INFO", app_version="1.0.0")
    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.init_language_config", side_effect=_noop), \
         patch("app.dependencies.AsyncClient"), \
         patch("app.services.embedding.EmbeddingService.__init__", return_value=None), \
         patch("app.services.llm.LLMService.__init__", return_value=None), \
         patch("app.config.get_settings", return_value=settings), \
         patch("app.middleware.auth.get_settings", return_value=settings), \
         patch("app.services.admin_session_service.validate_session",
               new=AsyncMock(return_value=session_user)), \
         patch("app.services.api_key_service.find_usable_key",
               new=AsyncMock(return_value={"name": "prod-server-forwarder", "active": True})), \
         patch("app.services.config_profile_service.get_production_selection",
               new=AsyncMock(return_value={"profile_id": _LIVE_PROFILE})), \
         patch("app.services.config_profile_service.get_festival_selection",
               new=AsyncMock(return_value={"profile_id": None})):
        import app.main as _main
        importlib.reload(_main)
        with TestClient(_main.app, raise_server_exceptions=False) as client:
            yield client


_SESSION = {"X-Admin-Session": "hhsess_x"}
_PROFILE_BODY = {"name": "x", "system_prompt": "s", "augmented_query_template": "a",
                 "greeting_template": "g"}

# Everything that changes what users get, who can log in, or shows user data.
_BLOCKED = [
    ("PATCH", "/admin/api/auth/users/o1", {"role": "super_admin"}),
    ("POST", "/admin/api/auth/users/o1/password", {"new_password": "x"}),
    ("DELETE", "/admin/api/auth/users/o1", None),
    ("POST", "/admin/api/auth/users", {"email": "a@b", "name": "a", "role": "super_admin", "password": "x"}),
    ("POST", "/admin/api/auth/invite-developer", {"email": "a@b", "name": "a"}),
    ("GET", "/admin/api/auth/users", None),
    ("POST", "/admin/api/api-keys", {"name": "mine"}),
    ("GET", "/admin/api/api-keys", None),
    ("POST", "/admin/api/api-keys/reactivate", {"key_prefix": "x"}),
    ("POST", "/admin/api/profiles/production", {"profile_id": "mine"}),
    ("POST", "/admin/api/profiles/festival", {"profile_id": "mine"}),
    ("DELETE", "/admin/api/profiles/old-v23", None),
    ("PUT", "/admin/api/deity-personas/krishna", {"identity": "x"}),
    ("PUT", "/admin/api/deity-mappings/krishna", {"corpus_god": "x"}),
    ("PUT", "/admin/api/chat-model", {"model_id": "x"}),
    ("POST", "/admin/api/notifications/broadcast", {}),
    ("POST", "/admin/api/users/grant-credits", {"user": "u", "messages": 9}),
    ("POST", "/admin/api/devotee-data/u1/forget-identity", None),
    ("GET", "/admin/api/feedback", None),
    ("GET", "/admin/api/analytics/trending", None),  # real users' message text
    ("GET", "/admin/api/analytics/overview", None),  # R-H84: carries the same trending list
    ("POST", "/admin/api/remote-config/sync", None),
    ("DELETE", "/admin/api/deity-media/krishna/image", None),
    ("DELETE", "/admin/api/scriptures/krishna/gita", None),
    ("POST", "/admin/api/archives/purge", None),
    ("GET", "/admin/api/clients", None),
    ("POST", "/admin/ingest/text", {}),
]

# The prompt page: read, save a draft, test chat, voice preview, test switches.
_ALLOWED = [
    ("GET", "/admin/api/whoami", None),
    ("POST", "/admin/api/auth/logout", None),
    ("GET", "/admin/api/profiles", None),
    ("GET", "/admin/api/profiles/production", None),
    ("GET", "/admin/api/profiles/festival", None),
    ("GET", "/admin/api/profiles/my-draft", None),
    ("POST", "/admin/api/profiles/my-draft", _PROFILE_BODY),
    ("POST", "/admin/api/profiles/my-draft/toggle", {"active": True}),
    ("POST", "/admin/api/profiles/test", {"query": "hi"}),
    ("GET", "/admin/api/chat-settings", None),
    ("PUT", "/admin/api/chat-settings", {"scope": "test", "rag_enabled": True}),
    ("GET", "/admin/api/chat-models", None),
    ("GET", "/admin/api/chat-model", None),
    ("GET", "/admin/api/deity-personas", None),
    ("GET", "/admin/api/deity-mappings", None),
    ("GET", "/admin/api/hindi-roman-words", None),
    ("GET", "/admin/api/voice-profiles", None),
    ("POST", "/admin/api/tts", {"text": "hi"}),
    ("GET", "/admin/api/scriptures", None),
]


def _send(client, method, path, body):
    return client.request(method, path, json=body, headers=_SESSION)


@pytest.mark.parametrize("method,path,body", _BLOCKED, ids=[f"{m} {p}" for m, p, _ in _BLOCKED])
def test_developer_is_blocked_outside_the_test_side(method, path, body):
    with _client(_DEV) as client:
        assert _send(client, method, path, body).status_code == 403


def test_developer_is_blocked_even_when_the_key_check_is_off():
    with _client(_DEV, enforce_keys=False) as client:
        assert _send(client, "PATCH", "/admin/api/auth/users/o1", {"role": "super_admin"}).status_code == 403


@pytest.mark.parametrize("method,path,body", _ALLOWED, ids=[f"{m} {p}" for m, p, _ in _ALLOWED])
def test_developer_can_use_the_prompt_page(method, path, body):
    with _client(_DEV) as client:
        assert _send(client, method, path, body).status_code != 403


def test_developer_cannot_edit_the_live_prompt():
    with _client(_DEV) as client:
        assert _send(client, "POST", f"/admin/api/profiles/{_LIVE_PROFILE}", _PROFILE_BODY).status_code == 403


def test_developer_cannot_edit_the_fallback_prompt():
    """R-H84: if the live pointer ever dangles, chat falls back to DEFAULT_PROFILE_ID."""
    from app.services.config_profile_service import DEFAULT_PROFILE_ID
    assert DEFAULT_PROFILE_ID != _LIVE_PROFILE
    with _client(_DEV) as client:
        assert _send(client, "POST", f"/admin/api/profiles/{DEFAULT_PROFILE_ID}", _PROFILE_BODY).status_code == 403


def test_test_chat_never_touches_a_real_chat_id():
    """R-H84: the test chat reads and writes only panel-preview- conversations, so a
    real chat's id (e.g. leaked) can't be loaded into or appended from the panel."""
    seen = {}

    async def fake_run_turn(**kw):
        seen["run_turn"] = kw["session_id"]
        return
        yield  # noqa: B901 - makes this an async generator

    history = MagicMock()
    history.get_history = AsyncMock(return_value=[])
    with _client(_DEV) as client, \
         patch("app.dependencies.get_chat_history_service", return_value=history), \
         patch("app.routers.chat.run_turn", new=fake_run_turn):
        resp = _send(client, "POST", "/admin/api/profiles/test",
                     {"query": "hi", "session_id": "3f2c9a1e-real-chat"})
    assert resp.status_code == 200
    history.get_history.assert_awaited_with("panel-preview-3f2c9a1e-real-chat")
    assert seen["run_turn"] == "panel-preview-3f2c9a1e-real-chat"


def test_developer_cannot_flip_live_switches():
    with _client(_DEV) as client:
        resp = _send(client, "PUT", "/admin/api/chat-settings", {"scope": "live", "rag_enabled": False})
    assert resp.status_code == 403


@pytest.mark.parametrize("method,path,body", [
    ("PATCH", "/admin/api/auth/users/v1", {"role": "developer"}),
    ("POST", "/admin/api/profiles/production", {"profile_id": "mine"}),
    ("POST", f"/admin/api/profiles/{_LIVE_PROFILE}", _PROFILE_BODY),
    ("PUT", "/admin/api/chat-settings", {"scope": "live", "rag_enabled": True}),
])
def test_super_admin_login_is_unchanged(method, path, body):
    with _client(_SUPER) as client:
        assert _send(client, method, path, body).status_code != 403


def test_server_api_key_is_unchanged():
    with _client(None) as client:
        resp = client.post("/admin/api/devotee-data/u1/forget-identity",
                           headers={"X-API-Key": "hhai_server"})
    assert resp.status_code != 403
