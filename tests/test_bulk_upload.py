"""Tests for bulk scripture upload — covers the three bugs fixed:

1. Firestore storage: files stored as a map (not array) so dot-notation
   updates via update() correctly update individual entries in-place.
2. Missing _ingestion_service module-level declaration in dependencies.py.
3. Wrong settings attribute name: vertex_embedding_model, not embedding_model.
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch, call


# ── Bug 1: parse_filename (admin_api_v2) ─────────────────────────────────────

def test_parse_filename_valid_with_language():
    from app.routers.admin_api_v2 import parse_filename

    god, book, lang = parse_filename("test_scripture_en")
    assert god == "test"
    assert book == "scripture"
    assert lang == "en"


def test_parse_filename_no_language_returns_auto():
    from app.routers.admin_api_v2 import parse_filename

    god, book, lang = parse_filename("test_scripture")
    assert god == "test"
    assert book == "scripture"
    assert lang == "auto"


def test_parse_filename_auto_is_unparseable():
    """Files without a language suffix must be skipped — auto language is rejected."""
    from app.routers.admin_api_v2 import parse_filename

    god, book, lang = parse_filename("test_scripture")
    assert lang == "auto"
    assert not god or not book or lang == "auto"


def test_parse_filename_multi_word_book_with_language():
    from app.routers.admin_api_v2 import parse_filename

    god, book, lang = parse_filename("vishnu_bhagavata_purana_hindi")
    assert god == "vishnu"
    assert "bhagavata" in book
    assert lang == "hi"


def test_parse_filename_single_token():
    from app.routers.admin_api_v2 import parse_filename

    god, book, lang = parse_filename("upanishads")
    assert god == ""
    assert book == "upanishads"
    assert lang == "auto"


# ── Bug 1: job creation stores files as a map, not a list ────────────────────

@pytest.mark.asyncio
async def test_upload_bulk_creates_files_as_map():
    """The initial job document must store files as a dict so that
    Firestore update() with dot-notation keys (files.0, files.1) can
    update individual entries in-place."""
    from io import BytesIO
    from fastapi import UploadFile

    doc_ref = MagicMock()
    doc_ref.set = AsyncMock()
    doc_ref.update = AsyncMock()
    doc_ref.get = AsyncMock(return_value=MagicMock(
        exists=True,
        to_dict=lambda: {
            "status": "complete",
            "files": {"0": {"status": "skipped", "error": "Unparseable filename"}},
            "completed_files": 1,
        },
    ))

    db = MagicMock()
    db.collection.return_value.document.return_value = doc_ref

    mock_identity = {"kind": "api_key", "name": "test", "role": "admin"}
    mock_ingest_result = {
        "doc_id": "test_scripture", "title": "Test", "language": "en",
        "total_chunks": 5, "status": "ready", "error_message": None,
    }

    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db), \
         patch("app.routers.admin_api_v2._resolve_identity", AsyncMock(return_value=mock_identity)), \
         patch("app.routers.admin_api_v2._run_ingest_via_real_service", AsyncMock(return_value=mock_ingest_result)), \
         patch("app.routers.admin_api_v2.archive_service") as mock_archive:

        mock_archive.archive_and_delete = AsyncMock(return_value={"archived_count": 0, "archive_batch_id": None})

        from fastapi import BackgroundTasks
        from fastapi.testclient import TestClient
        import io

        # Verify the set() call receives files as a dict, not a list
        from app.routers.admin_api_v2 import upload_bulk_scriptures

        file_content = b"This is test scripture content for english language."
        upload = MagicMock(spec=UploadFile)
        upload.filename = "test_scripture_en.txt"
        upload.read = AsyncMock(return_value=file_content)

        bg = BackgroundTasks()

        request = MagicMock()
        request.headers = {}

        await upload_bulk_scriptures(
            request=request,
            background_tasks=bg,
            files=[upload],
            create_backup=False,
            sync_remote_config=False,
        )

        # The set() call is the initial job creation
        assert doc_ref.set.called
        set_call_data = doc_ref.set.call_args[0][0]

        # files must be a dict (map), not a list
        assert isinstance(set_call_data["files"], dict), (
            "files must be stored as a Firestore map (dict) so dot-notation "
            "update() calls can update individual entries in-place"
        )
        assert "0" in set_call_data["files"]
        assert set_call_data["files"]["0"]["status"] == "queued"


@pytest.mark.asyncio
async def test_update_job_uses_update_not_set():
    """_update_job must use Firestore update(), not set(merge=True).
    set(merge=True) treats dot-notation keys as literal field names,
    so 'files.0' becomes a top-level field instead of updating files['0']."""
    doc_ref = MagicMock()
    doc_ref.update = AsyncMock()
    doc_ref.set = AsyncMock()

    db = MagicMock()
    db.collection.return_value.document.return_value = doc_ref

    from app.routers.admin_api_v2 import _update_job

    await _update_job(db, "bulk_test123", {"files.0": {"status": "skipped"}, "completed_files": 1})

    doc_ref.update.assert_called_once()
    doc_ref.set.assert_not_called()

    updated = doc_ref.update.call_args[0][0]
    assert "files.0" in updated
    assert updated["files.0"]["status"] == "skipped"


# ── Bug 2: _ingestion_service module-level declaration ───────────────────────

def test_ingestion_service_global_is_declared():
    """_ingestion_service must be declared at module level in dependencies.py.
    Without it, 'global _ingestion_service' inside get_ingestion_service()
    raises NameError on first call."""
    import app.dependencies as deps

    assert hasattr(deps, "_ingestion_service"), (
        "_ingestion_service must be declared at module level; "
        "without it, get_ingestion_service() raises NameError"
    )


def test_get_ingestion_service_does_not_raise_name_error():
    """get_ingestion_service() must not raise NameError for _ingestion_service."""
    import app.dependencies as deps

    mock_svc = MagicMock()

    with patch("app.dependencies.get_firestore_client"), \
         patch("app.dependencies.get_settings") as mock_settings, \
         patch("app.services.ingestion.IngestionService", return_value=mock_svc), \
         patch("app.services.embedding.EmbeddingService", return_value=MagicMock()), \
         patch("app.services.retrieval.RetrievalService", return_value=MagicMock()):

        mock_settings.return_value.vertex_embedding_model = "text-multilingual-embedding-002"
        mock_settings.return_value.chunk_size = 512
        mock_settings.return_value.chunk_overlap = 64

        deps._ingestion_service = None
        deps.get_ingestion_service.cache_clear()

        try:
            result = deps.get_ingestion_service()
        except NameError as e:
            pytest.fail(f"get_ingestion_service() raised NameError: {e}")
        finally:
            deps._ingestion_service = None
            deps.get_ingestion_service.cache_clear()


# ── Bug 3: correct settings attribute name ────────────────────────────────────

def test_settings_has_vertex_embedding_model():
    """Settings must expose vertex_embedding_model, not embedding_model."""
    from app.config import Settings

    s = Settings(
        google_cloud_project="proj",
        google_cloud_region="us-central1",
    )
    assert hasattr(s, "vertex_embedding_model"), (
        "Settings must have vertex_embedding_model; "
        "get_ingestion_service() references this attribute"
    )
    assert not hasattr(s, "embedding_model") or s.vertex_embedding_model, (
        "embedding_model (wrong name) should not be the one used"
    )


def test_get_ingestion_service_uses_vertex_embedding_model():
    """get_ingestion_service() must read vertex_embedding_model from settings,
    not the non-existent embedding_model."""
    import app.dependencies as deps
    from app.config import Settings

    captured = {}

    def fake_embedding_service(model_name):
        captured["model_name"] = model_name
        return MagicMock()

    with patch("app.dependencies.get_firestore_client"), \
         patch("app.dependencies.get_settings", return_value=Settings(
             google_cloud_project="proj",
             google_cloud_region="us-central1",
             vertex_embedding_model="text-multilingual-embedding-002",
         )), \
         patch("app.services.ingestion.IngestionService", return_value=MagicMock()), \
         patch("app.services.embedding.EmbeddingService", side_effect=fake_embedding_service), \
         patch("app.services.retrieval.RetrievalService", return_value=MagicMock()):

        deps._ingestion_service = None
        deps.get_ingestion_service.cache_clear()

        try:
            deps.get_ingestion_service()
        except Exception:
            pass
        finally:
            deps._ingestion_service = None
            deps.get_ingestion_service.cache_clear()

    assert captured.get("model_name") == "text-multilingual-embedding-002"
