"""Shared pytest fixtures for HareHareAI tests."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.config import Settings


@pytest.fixture
def mock_settings() -> Settings:
    return Settings(
        google_cloud_project="test-project",
        google_cloud_region="us-central1",
        vertex_embedding_model="text-multilingual-embedding-002",
        vertex_llm_model="gemini-2.5-flash",
    )


@pytest.fixture
def mock_embedding_service():
    svc = MagicMock()
    svc.embed_text = AsyncMock(return_value=[0.0] * 768)
    svc.embed_batch = AsyncMock(side_effect=lambda texts: [[0.0] * 768] * len(texts))
    return svc


@pytest.fixture
def mock_firestore():
    db = MagicMock()
    doc_ref = MagicMock()
    doc_ref.set = AsyncMock()
    doc_ref.get = AsyncMock(return_value=MagicMock(exists=True, to_dict=lambda: {}))
    db.collection.return_value.document.return_value = doc_ref
    return db


@pytest.fixture
def test_client():
    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.get_firestore_client"), \
         patch("app.dependencies.get_embedding_service"), \
         patch("app.dependencies.get_retrieval_service"), \
         patch("app.dependencies.get_llm_service"):
        from app.main import app  # noqa: PLC0415
        with TestClient(app) as client:
            yield client
