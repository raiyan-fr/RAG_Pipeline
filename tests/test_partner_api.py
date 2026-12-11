"""RG-H180: a read-only partner key for the outside team that builds its own chat engine.

Owner, 1 Dec: they may READ every ingested scripture passage, our prompts, personas and
practice maps (the panel already shows those to their developer login), and chat quality
numbers (aggregates, never message text). Nothing else, and never a write.

A partner key is an ordinary API key with role "partner". Keys without a role keep full
access, exactly as today. A partner key:
- may call only an allow-list of GET routes (deny by default, like the developer login);
- cannot open the chat socket (it would chat as any uid on our bill);
- is never a super_admin identity inside the panel handlers.
"""
from __future__ import annotations

import importlib
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.middleware import auth

PARTNER = {"name": "vendor-partner", "active": True, "expires_at": None, "role": "partner"}
FULL = {"name": "prod-server-forwarder", "active": True, "expires_at": None}
_ENFORCED = SimpleNamespace(enforce_api_keys=True, api_key_header="X-API-Key")
_KEY = {"X-API-Key": "hhai_x"}


def _db(data: dict | None) -> MagicMock:
    doc = MagicMock(exists=data is not None)
    doc.to_dict.return_value = data
    db = MagicMock()
    db.collection.return_value.document.return_value.get = AsyncMock(return_value=doc)
    return db


def _call(key_data: dict, method: str, path: str) -> int:
    """The real key middleware in front of a catch-all route: 200 = let through."""
    app = FastAPI()
    app.add_middleware(auth.APIKeyMiddleware)
    app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])(lambda path: {"ok": True})
    with patch.object(auth, "get_settings", return_value=_ENFORCED), \
         patch("app.dependencies.get_firestore_client", return_value=_db(key_data)):
        return TestClient(app).request(method, path, headers=_KEY).status_code


ALLOWED = [
    "/admin/api/profiles",
    "/admin/api/profiles/production",
    "/admin/api/profiles/festival",
    "/admin/api/profiles/v26",
    "/admin/api/deity-mappings",
    "/admin/api/deity-personas",
    "/admin/api/deity-personas/krishna",
    "/admin/api/scriptures",
    "/admin/api/chat-settings",
    "/admin/api/partner/passages",
    "/admin/api/partner/quality",
]

BLOCKED = [
    ("POST", "/admin/api/profiles/production"),       # switch the live prompt
    ("POST", "/admin/api/profiles/test"),             # model calls on our bill
    ("PUT", "/admin/api/chat-settings"),
    ("PUT", "/admin/api/deity-mappings/krishna"),
    ("PUT", "/admin/api/deity-personas/krishna"),
    ("DELETE", "/admin/api/scriptures/krishna/gita v2"),
    ("POST", "/admin/api/scriptures/upload-bulk"),
    ("POST", "/admin/ingest/text"),
    ("GET", "/admin/api/api-keys"),
    ("POST", "/admin/api/api-keys"),
    ("GET", "/admin/api/auth/users"),
    ("GET", "/admin/api/analytics/overview"),          # carries users' messages
    ("GET", "/admin/api/analytics/trending"),
    ("GET", "/admin/api/feedback"),
    ("GET", "/admin/api/remote-config"),
    ("GET", "/admin/api/notifications/broadcasts"),
    ("POST", "/admin/api/devotee-data/u1/forget-identity"),
    ("POST", "/admin/api/users/grant-credits"),
    ("POST", "/admin/api/partner/passages"),           # read-only even on its own routes
    ("GET", "/admin/api/partner/anything-else"),
]


@pytest.mark.parametrize("path", ALLOWED)
def test_partner_key_reads_the_allow_list(path):
    assert _call(PARTNER, "GET", path) == 200


@pytest.mark.parametrize("method,path", BLOCKED)
def test_partner_key_is_denied_everything_else(method, path):
    assert _call(PARTNER, method, path) == 403


def test_partner_key_may_post_the_astro_chart():
    # Owner 11 Dec: the outside team gets the Astro screen's chart for birth details they type in.
    # The route itself forces their calls onto a test id (test_astro_chart_api.py).
    assert _call(PARTNER, "POST", "/admin/api/astro/chart") == 200
    assert _call(PARTNER, "POST", "/admin/api/astro/chart/x") == 403


@pytest.mark.parametrize("method,path", BLOCKED)
def test_keys_without_a_role_are_unchanged(method, path):
    assert _call(FULL, method, path) == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("data,ok", [(PARTNER, False), (FULL, True)])
async def test_partner_key_cannot_open_the_chat_socket(data, ok):
    with patch.object(auth, "get_settings", return_value=_ENFORCED), \
         patch("app.dependencies.get_firestore_client", return_value=_db(data)):
        assert await auth.validate_ws_api_key("hhai_x") is ok


@pytest.mark.asyncio
async def test_partner_key_is_never_a_super_admin_identity():
    from app.routers import admin_api_v2

    request = MagicMock()
    request.headers = _KEY
    with patch.object(admin_api_v2, "get_firestore_client", return_value=_db(PARTNER)):
        assert (await admin_api_v2._resolve_identity(request))["role"] == "partner"
    with patch.object(admin_api_v2, "get_firestore_client", return_value=_db(FULL)):
        assert (await admin_api_v2._resolve_identity(request))["role"] == "super_admin"


@pytest.mark.asyncio
async def test_create_api_key_stores_a_role_only_when_given():
    from app.services import api_key_service

    db = MagicMock()
    db.collection.return_value.document.return_value.set = AsyncMock()
    await api_key_service.create_api_key(db, "vendor", role="partner")
    assert db.collection.return_value.document.return_value.set.call_args[0][0]["role"] == "partner"
    await api_key_service.create_api_key(db, "server")
    assert "role" not in db.collection.return_value.document.return_value.set.call_args[0][0]


# ── data shapes ──────────────────────────────────────────────────────────────

_CHUNK = {
    "chunk_id": "gita v2:2:47", "doc_id": "gita v2", "god": "krishna", "language": "mul",
    "scripture": "gita v2", "text": "कर्मण्येवाधिकारस्ते…\nतुम्हारा अधिकार…\nYou have a right…",
    "embedding": [0.1] * 768, "chunk_index": 0, "char_start": 0, "char_end": 0,
    "metadata": {"book": "gita v2", "god": "krishna", "title": "Bhagavad Gita", "chapter": "2",
                 "verse": "47", "speaker": "Krishna", "addressed_to": "Arjuna", "kind": "teaching",
                 "cautions": [], "translation_method": "Hindi + English: AI"},
}


def test_passage_keeps_text_and_tags_and_drops_the_vector():
    from app.services import partner_data

    p = partner_data.passage(_CHUNK)
    assert p["id"] == "gita v2:2:47" and p["text"].startswith("कर्मण्येवाधिकारस्ते")
    assert (p["book"], p["chapter"], p["verse"], p["speaker"], p["kind"]) == (
        "gita v2", "2", "47", "Krishna", "teaching")
    assert p["cautions"] == [] and p["title"] == "Bhagavad Gita"
    assert "embedding" not in p and "embedding" not in str(p)


@pytest.mark.asyncio
async def test_book_passages_filters_by_god_and_book_and_never_reads_vectors():
    from app.services import partner_data

    doc = MagicMock()
    doc.to_dict.return_value = {k: v for k, v in _CHUNK.items() if k != "embedding"}
    query = MagicMock()
    query.where.return_value = query
    query.select.return_value = query
    query.get = AsyncMock(return_value=[doc])
    db = MagicMock()
    db.collection.return_value = query

    out = await partner_data.book_passages(db, "krishna", "gita v2")

    db.collection.assert_called_with("chunks")
    filters = [c.kwargs["filter"] for c in query.where.call_args_list]
    assert [(f.field_path, f.value) for f in filters] == [("metadata.god", "krishna"), ("metadata.book", "gita v2")]
    assert "embedding" not in query.select.call_args[0][0]
    assert [p["id"] for p in out] == ["gita v2:2:47"]


def test_quality_snapshot_has_numbers_only():
    from app.services import partner_data

    report = {"krishna": {"chats": 426, "repeat_rate": 0.162, "verse_replies": 465, "top5_verse_share": 0.344,
                          "top_verses": [("मन्मना भव", 86)], "practice_replies": 247,
                          "top_practice": "radha_krishna_puja", "top_practice_share": 0.309}}
    snap = partner_data.quality_snapshot(report, "2026-11-21", "2026-12-01", people=404)
    assert snap["window"] == {"since": "2026-11-21", "until": "2026-12-01"} and snap["people"] == 404
    g = snap["gods"]["krishna"]
    assert g["verse_replies"] == 465 and g["top5_verse_share"] == 0.344
    assert g["top_verses"] == [{"verse": "मन्मना भव", "replies": 86}]


# ── the two new routes ───────────────────────────────────────────────────────

@contextmanager
def _app():
    async def _noop(): pass

    settings = MagicMock(google_cloud_project="test-proj", gcs_deity_media_bucket="b",
                         enforce_api_keys=False, api_key_header="X-API-Key",
                         log_level="INFO", app_version="1.0.0")
    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.init_language_config", side_effect=_noop), \
         patch("app.dependencies.AsyncClient"), \
         patch("app.services.embedding.EmbeddingService.__init__", return_value=None), \
         patch("app.services.llm.LLMService.__init__", return_value=None), \
         patch("app.config.get_settings", return_value=settings), \
         patch("app.middleware.auth.get_settings", return_value=settings):
        import app.main as _main
        importlib.reload(_main)
        with TestClient(_main.app, raise_server_exceptions=False) as client:
            yield client


def test_passages_route_returns_one_book():
    from app.services import partner_data

    rows = [partner_data.passage(_CHUNK)]
    with patch("app.services.partner_data.book_passages", new=AsyncMock(return_value=rows)), _app() as c:
        r = c.get("/admin/api/partner/passages", params={"god": "krishna", "book": "gita v2"})
        missing = c.get("/admin/api/partner/passages")
    assert r.status_code == 200
    assert r.json() == {"god": "krishna", "book": "gita v2", "count": 1, "passages": rows}
    assert missing.status_code == 422


def test_quality_route_lists_snapshots():
    snaps = [{"window": {"since": "2026-11-21", "until": "2026-12-01"}, "gods": {}}]
    with patch("app.services.partner_data.quality_snapshots", new=AsyncMock(return_value=snaps)), _app() as c:
        r = c.get("/admin/api/partner/quality")
    assert r.status_code == 200 and r.json() == {"snapshots": snaps}
