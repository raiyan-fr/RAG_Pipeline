"""Tests for deity media — GCS upload, Firestore persistence, and HTTP endpoints.

Covers:
  - app/services/deity_media_service.py  (unit)
  - app/routers/admin_api_v2.py          (deity-media routes, integration via TestClient)
  - app/middleware/auth.py               (GET /deity-media is public, POST requires auth)
  - app/config.py                        (gcs_deity_media_bucket setting)
"""
from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

@contextmanager
def _make_client(*, bucket: str = "test-bucket", enforce_keys: bool = False):
    """Context manager that yields a TestClient with heavy deps patched out.

    The bucket and enforce_keys patches stay alive for the whole block so
    requests made inside the ``with`` see the correct settings.
    """
    async def _noop(): pass

    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.init_language_config", side_effect=_noop), \
         patch("app.dependencies.AsyncClient"), \
         patch("app.services.embedding.EmbeddingService.__init__", return_value=None), \
         patch("app.services.llm.LLMService.__init__", return_value=None), \
         patch("app.config.get_settings", return_value=MagicMock(
             google_cloud_project="test-proj",
             gcs_deity_media_bucket=bucket,
             enforce_api_keys=enforce_keys,
             log_level="INFO",
             app_version="1.0.0",
         )), \
         patch("app.middleware.auth.get_settings", return_value=MagicMock(
             google_cloud_project="test-proj",
             gcs_deity_media_bucket=bucket,
             enforce_api_keys=enforce_keys,
             api_key_header="X-API-Key",
             log_level="INFO",
             app_version="1.0.0",
         )):
        import importlib
        import app.main as _main
        importlib.reload(_main)
        with TestClient(_main.app, raise_server_exceptions=False) as client:
            yield client


# get_firestore_client is imported at the top of admin_api_v2, so we must
# patch it in the *router module's* namespace, not app.dependencies.
_FS_PATCH = "app.routers.admin_api_v2.get_firestore_client"


def _tiny_png() -> bytes:
    """Minimal 1x1 white PNG that Pillow can open (converted to WebP in the endpoint)."""
    import struct  # noqa: PLC0415
    import zlib    # noqa: PLC0415
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    idat = _chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff"))
    iend = _chunk(b"IEND", b"")
    return sig + ihdr + idat + iend


def _minimal_mp3() -> bytes:
    """32-byte stub that passes the 20 MB size guard."""
    return b"\xff\xfb\x90\x00" + b"\x00" * 28


def _db_mock_with_stream(*docs):
    """Firestore db mock whose collection().stream() yields the given MagicMock docs."""
    async def _stream():
        for d in docs:
            yield d

    db = MagicMock()
    db.collection.return_value.stream.return_value = _stream()
    return db


def _db_mock_with_doc(data: dict | None):
    """Firestore db mock whose document().get() returns a snapshot containing data."""
    snap = MagicMock()
    snap.to_dict.return_value = data
    doc_ref = MagicMock()
    doc_ref.get = AsyncMock(return_value=snap)
    doc_ref.set = AsyncMock()
    doc_ref.update = AsyncMock()
    db = MagicMock()
    db.collection.return_value.document.return_value = doc_ref
    return db


# ─────────────────────────────────────────────────────────────────────────────
# Config
# ─────────────────────────────────────────────────────────────────────────────

class TestConfig:
    def test_gcs_deity_media_bucket_field_default_is_empty(self):
        """The code-defined default for gcs_deity_media_bucket must be ''."""
        from app.config import Settings  # noqa: PLC0415
        assert Settings.model_fields["gcs_deity_media_bucket"].default == ""

    def test_gcs_deity_media_bucket_read_from_env(self, monkeypatch):
        monkeypatch.setenv("GCS_DEITY_MEDIA_BUCKET", "my-bucket")
        from app.config import Settings
        s = Settings(google_cloud_project="p")
        assert s.gcs_deity_media_bucket == "my-bucket"


# ─────────────────────────────────────────────────────────────────────────────
# deity_media_service — unit tests
# ─────────────────────────────────────────────────────────────────────────────

class TestDeityMediaServiceGCS:
    @pytest.mark.asyncio
    async def test_upload_file_returns_public_url(self):
        from app.services import deity_media_service as dms
        fake_blob = MagicMock()
        fake_blob.public_url = "https://storage.googleapis.com/b/deity_media/krishna.webp"
        fake_bucket = MagicMock(blob=MagicMock(return_value=fake_blob))
        fake_client = MagicMock(bucket=MagicMock(return_value=fake_bucket))

        with patch("app.services.deity_media_service._gcs_client", return_value=fake_client):
            url = await dms.upload_file("proj", "b", "deity_media/krishna.webp", b"data", "image/webp")

        # URL is constructed client-side (no make_public — uniform bucket-level access)
        # and carries a ?v= cache-buster so a re-upload to the same fixed object
        # path is not masked by GCS's 1-hour public cache-control.
        base, _, version = url.partition("?v=")
        assert base == "https://storage.googleapis.com/b/deity_media/krishna.webp"
        assert version.isdigit()
        fake_blob.upload_from_string.assert_called_once_with(b"data", content_type="image/webp")

    @pytest.mark.asyncio
    async def test_delete_file_returns_true_when_exists(self):
        from app.services import deity_media_service as dms
        fake_blob = MagicMock()
        fake_bucket = MagicMock(blob=MagicMock(return_value=fake_blob))
        fake_client = MagicMock(bucket=MagicMock(return_value=fake_bucket))

        with patch("app.services.deity_media_service._gcs_client", return_value=fake_client):
            assert await dms.delete_file("proj", "b", "deity_media/krishna.webp") is True

    @pytest.mark.asyncio
    async def test_delete_file_returns_false_when_missing(self):
        from google.cloud.exceptions import NotFound
        from app.services import deity_media_service as dms
        fake_blob = MagicMock(delete=MagicMock(side_effect=NotFound("nope")))
        fake_bucket = MagicMock(blob=MagicMock(return_value=fake_blob))
        fake_client = MagicMock(bucket=MagicMock(return_value=fake_bucket))

        with patch("app.services.deity_media_service._gcs_client", return_value=fake_client):
            assert await dms.delete_file("proj", "b", "deity_media/krishna.webp") is False


class TestDeityMediaServiceFirestore:
    @pytest.mark.asyncio
    async def test_save_media_url_upserts_with_merge(self):
        from app.services import deity_media_service as dms
        doc_ref = MagicMock()
        doc_ref.set = AsyncMock()
        db = MagicMock()
        db.collection.return_value.document.return_value = doc_ref

        await dms.save_media_url(db, "krishna", "image_url", "https://x.com/k.webp", 142.3)

        doc_ref.set.assert_awaited_once()
        payload, kwargs = doc_ref.set.call_args[0][0], doc_ref.set.call_args[1]
        assert payload["image_url"] == "https://x.com/k.webp"
        assert payload["image_size_kb"] == 142.3
        assert kwargs.get("merge") is True

    @pytest.mark.asyncio
    async def test_get_media_record_returns_dict(self):
        from app.services import deity_media_service as dms
        snap = MagicMock()
        snap.to_dict.return_value = {"image_url": "https://x.com/k.webp"}
        doc_ref = MagicMock()
        doc_ref.get = AsyncMock(return_value=snap)
        db = MagicMock()
        db.collection.return_value.document.return_value = doc_ref

        assert (await dms.get_media_record(db, "krishna"))["image_url"] == "https://x.com/k.webp"

    @pytest.mark.asyncio
    async def test_get_media_record_returns_empty_when_missing(self):
        from app.services import deity_media_service as dms
        snap = MagicMock()
        snap.to_dict.return_value = None
        doc_ref = MagicMock()
        doc_ref.get = AsyncMock(return_value=snap)
        db = MagicMock()
        db.collection.return_value.document.return_value = doc_ref

        assert await dms.get_media_record(db, "krishna") == {}

    @pytest.mark.asyncio
    async def test_list_all_media_returns_all_docs(self):
        from app.services import deity_media_service as dms

        async def _stream():
            for deity, data in [
                ("krishna", {"image_url": "https://x.com/k.webp", "music_url": "https://x.com/k.mp3"}),
                ("shiva",   {"image_url": "https://x.com/s.webp"}),
            ]:
                doc = MagicMock()
                doc.id = deity
                doc.to_dict.return_value = data
                yield doc

        db = MagicMock()
        db.collection.return_value.stream.return_value = _stream()
        result = await dms.list_all_media(db)
        assert set(result.keys()) == {"krishna", "shiva"}
        assert result["krishna"]["image_url"] == "https://x.com/k.webp"
        assert result["shiva"].get("music_url") is None


# ─────────────────────────────────────────────────────────────────────────────
# GET /admin/api/deity-media
# ─────────────────────────────────────────────────────────────────────────────

class TestListDeityMedia:
    def test_returns_200_with_populated_map(self):
        doc = MagicMock()
        doc.id = "krishna"
        doc.to_dict.return_value = {
            "image_url": "https://storage.googleapis.com/b/deity_media/krishna.webp",
            "music_url": "https://storage.googleapis.com/b/deity_media/krishna_music.mp3",
        }
        with _make_client() as client, patch(_FS_PATCH, return_value=_db_mock_with_stream(doc)):
            resp = client.get("/admin/api/deity-media")
        assert resp.status_code == 200
        assert "krishna" in resp.json()["media"]

    def test_returns_200_empty_when_no_records(self):
        with _make_client() as client, patch(_FS_PATCH, return_value=_db_mock_with_stream()):
            resp = client.get("/admin/api/deity-media")
        assert resp.status_code == 200
        assert resp.json()["media"] == {}


# ─────────────────────────────────────────────────────────────────────────────
# GET /admin/api/deity-media/{deity}
# ─────────────────────────────────────────────────────────────────────────────

class TestGetSingleDeityMedia:
    def test_returns_200_for_known_deity(self):
        db = _db_mock_with_doc({"image_url": "https://storage.googleapis.com/b/shiva.webp"})
        with _make_client() as client, patch(_FS_PATCH, return_value=db):
            resp = client.get("/admin/api/deity-media/shiva")
        assert resp.status_code == 200
        assert "image_url" in resp.json()

    def test_returns_404_for_unknown_deity(self):
        db = _db_mock_with_doc(None)
        with _make_client() as client, patch(_FS_PATCH, return_value=db):
            resp = client.get("/admin/api/deity-media/no_such_god")
        assert resp.status_code == 404


# ─────────────────────────────────────────────────────────────────────────────
# POST /admin/api/deity-media/{deity}/image
# ─────────────────────────────────────────────────────────────────────────────

_GCS_URL = "https://storage.googleapis.com/test-bucket/deity_media/krishna.webp"


class TestUploadDeityImage:
    def test_valid_png_returns_200_and_gcs_url(self):
        db = _db_mock_with_doc({})
        with _make_client() as client, \
             patch(_FS_PATCH, return_value=db), \
             patch("app.services.deity_media_service.upload_file", new=AsyncMock(return_value=_GCS_URL)), \
             patch("app.services.deity_media_service.save_media_url", new=AsyncMock()):
            resp = client.post(
                "/admin/api/deity-media/krishna/image",
                files={"file": ("krishna.png", _tiny_png(), "image/png")},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["deity"] == "krishna"
        assert "storage.googleapis.com" in body["image_url"]

    def test_hyphen_in_name_normalised_to_underscore(self):
        db = _db_mock_with_doc({})
        captured: list[str] = []

        async def _capture(project, bucket, obj, data, ct):
            captured.append(obj)
            return f"https://storage.googleapis.com/{bucket}/{obj}"

        with _make_client() as client, \
             patch(_FS_PATCH, return_value=db), \
             patch("app.services.deity_media_service.upload_file", side_effect=_capture), \
             patch("app.services.deity_media_service.save_media_url", new=AsyncMock()):
            client.post(
                "/admin/api/deity-media/kali-ma/image",
                files={"file": ("k.png", _tiny_png(), "image/png")},
            )
        assert captured and "kali_ma" in captured[0]

    def test_unsupported_content_type_returns_400(self):
        with _make_client() as client:
            resp = client.post(
                "/admin/api/deity-media/krishna/image",
                files={"file": ("note.txt", b"hello", "text/plain")},
            )
        assert resp.status_code == 400

    def test_no_bucket_configured_returns_503(self):
        with _make_client(bucket="") as client:
            resp = client.post(
                "/admin/api/deity-media/krishna/image",
                files={"file": ("k.png", _tiny_png(), "image/png")},
            )
        assert resp.status_code == 503


# ─────────────────────────────────────────────────────────────────────────────
# POST /admin/api/deity-media/{deity}/music
# ─────────────────────────────────────────────────────────────────────────────

_GCS_MUSIC_URL = "https://storage.googleapis.com/test-bucket/deity_media/krishna_music.mp3"


class TestUploadDeityMusic:
    def test_valid_mp3_returns_200_and_music_url(self):
        db = _db_mock_with_doc({})
        with _make_client() as client, \
             patch(_FS_PATCH, return_value=db), \
             patch("app.services.deity_media_service.upload_file", new=AsyncMock(return_value=_GCS_MUSIC_URL)), \
             patch("app.services.deity_media_service.save_media_url", new=AsyncMock()):
            resp = client.post(
                "/admin/api/deity-media/krishna/music",
                files={"file": ("bhajan.mp3", _minimal_mp3(), "audio/mpeg")},
            )
        assert resp.status_code == 200
        assert "music_url" in resp.json()

    def test_unsupported_extension_returns_400(self):
        with _make_client() as client:
            resp = client.post(
                "/admin/api/deity-media/krishna/music",
                files={"file": ("track.flac", b"\x00" * 64, "audio/flac")},
            )
        assert resp.status_code == 400

    def test_oversized_file_returns_413(self):
        big = b"\x00" * (21 * 1024 * 1024)
        with _make_client() as client:
            resp = client.post(
                "/admin/api/deity-media/krishna/music",
                files={"file": ("huge.mp3", big, "audio/mpeg")},
            )
        assert resp.status_code == 413

    def test_no_bucket_configured_returns_503(self):
        with _make_client(bucket="") as client:
            resp = client.post(
                "/admin/api/deity-media/krishna/music",
                files={"file": ("song.mp3", _minimal_mp3(), "audio/mpeg")},
            )
        assert resp.status_code == 503


# ─────────────────────────────────────────────────────────────────────────────
# DELETE /admin/api/deity-media/{deity}/{type}
# ─────────────────────────────────────────────────────────────────────────────

class TestDeleteDeityMedia:
    def test_delete_image_success(self):
        db = _db_mock_with_doc({})
        with _make_client() as client, \
             patch(_FS_PATCH, return_value=db), \
             patch("app.services.deity_media_service.delete_file", new=AsyncMock(return_value=True)), \
             patch("app.services.deity_media_service.delete_media_field", new=AsyncMock()):
            resp = client.delete("/admin/api/deity-media/krishna/image")
        assert resp.status_code == 200
        assert resp.json()["deleted"] == "image"

    def test_delete_image_404_when_not_in_gcs(self):
        db = _db_mock_with_doc({})
        with _make_client() as client, \
             patch(_FS_PATCH, return_value=db), \
             patch("app.services.deity_media_service.delete_file", new=AsyncMock(return_value=False)), \
             patch("app.services.deity_media_service.delete_media_field", new=AsyncMock()):
            resp = client.delete("/admin/api/deity-media/krishna/image")
        assert resp.status_code == 404

    def test_delete_music_tries_extensions_and_succeeds(self):
        db = _db_mock_with_doc({})

        async def _only_mp3(project, bucket, obj):
            return obj.endswith(".mp3")

        with _make_client() as client, \
             patch(_FS_PATCH, return_value=db), \
             patch("app.services.deity_media_service.delete_file", side_effect=_only_mp3), \
             patch("app.services.deity_media_service.delete_media_field", new=AsyncMock()):
            resp = client.delete("/admin/api/deity-media/krishna/music")
        assert resp.status_code == 200
        assert resp.json()["deleted"] == "music"

    def test_delete_music_404_when_no_file_in_gcs(self):
        db = _db_mock_with_doc({})
        with _make_client() as client, \
             patch(_FS_PATCH, return_value=db), \
             patch("app.services.deity_media_service.delete_file", new=AsyncMock(return_value=False)), \
             patch("app.services.deity_media_service.delete_media_field", new=AsyncMock()):
            resp = client.delete("/admin/api/deity-media/krishna/music")
        assert resp.status_code == 404

    def test_invalid_media_type_returns_400(self):
        db = _db_mock_with_doc({})
        with _make_client() as client, patch(_FS_PATCH, return_value=db):
            resp = client.delete("/admin/api/deity-media/krishna/video")
        assert resp.status_code == 400


# ─────────────────────────────────────────────────────────────────────────────
# Auth middleware — GET is public, POST requires key
# ─────────────────────────────────────────────────────────────────────────────

class TestDeityMediaAuth:
    def test_get_list_without_api_key_is_200(self):
        """Android app must be able to list media without an API key."""
        with _make_client(enforce_keys=True) as client, \
             patch(_FS_PATCH, return_value=_db_mock_with_stream()):
            resp = client.get("/admin/api/deity-media")
        assert resp.status_code == 200

    def test_get_single_without_api_key_is_not_401(self):
        db = _db_mock_with_doc({"image_url": "https://x.com/k.webp"})
        with _make_client(enforce_keys=True) as client, patch(_FS_PATCH, return_value=db):
            resp = client.get("/admin/api/deity-media/krishna")
        assert resp.status_code != 401

    def test_post_image_without_api_key_returns_401(self):
        """Upload endpoint must be auth-gated when enforce_api_keys=True."""
        with _make_client(enforce_keys=True) as client:
            resp = client.post(
                "/admin/api/deity-media/krishna/image",
                files={"file": ("k.png", _tiny_png(), "image/png")},
            )
        assert resp.status_code == 401


class TestMiddlewareSessionAndPanel:
    """R-C2/R-C6: a bare X-Admin-Session header must not bypass the key check."""

    _VALIDATE = "app.services.admin_session_service.validate_session"

    def test_fake_session_on_ingest_is_401(self):
        with _make_client(enforce_keys=True) as client, \
             patch("app.dependencies.get_firestore_client"), \
             patch(self._VALIDATE, new=AsyncMock(return_value=None)):
            resp = client.post("/admin/ingest/text", json={},
                               headers={"X-Admin-Session": "garbage"})
        assert resp.status_code == 401

    def test_valid_session_passes_middleware(self):
        with _make_client(enforce_keys=True) as client, \
             patch("app.dependencies.get_firestore_client"), \
             patch(self._VALIDATE, new=AsyncMock(return_value={"user_id": "u"})):
            resp = client.post("/admin/ingest/text", json={},
                               headers={"X-Admin-Session": "good"})
        assert resp.status_code == 422  # reached the route; body validation failed

    def test_no_credentials_on_ingest_is_401(self):
        with _make_client(enforce_keys=True) as client:
            resp = client.post("/admin/ingest/text", json={})
        assert resp.status_code == 401

    def test_panel_bundle_is_public(self):
        with _make_client(enforce_keys=True) as client:
            for p in ("/", "/index.html", "/assets/missing.js"):
                assert client.get(p).status_code != 401, p
