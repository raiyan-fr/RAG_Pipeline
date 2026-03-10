"""Tests for retrieval service."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.document import DocumentChunk
from app.services.retrieval import RetrievalService


@pytest.fixture
def retrieval_svc(mock_firestore, mock_embedding_service):
    return RetrievalService(
        db=mock_firestore,
        embedding_svc=mock_embedding_service,
        max_retrieval_docs=20,
        rerank_top_k=5,
    )


def _make_chunk_doc(i: int) -> MagicMock:
    doc = MagicMock()
    doc.to_dict.return_value = {
        "chunk_id": f"chunk-{i}",
        "doc_id": "doc-1",
        "text": f"Scripture text {i}",
        "embedding": [float(i) * 0.01] * 768,
        "language": "en",
        "chunk_index": i,
        "char_start": i * 100,
        "char_end": (i + 1) * 100,
        "metadata": {"title": "Test Scripture"},
        "created_at": datetime.utcnow(),
    }
    return doc


@pytest.mark.asyncio
async def test_retrieve_returns_top_k(retrieval_svc, mock_firestore):
    fake_docs = [_make_chunk_doc(i) for i in range(20)]
    mock_vq = AsyncMock()
    mock_vq.get = AsyncMock(return_value=fake_docs)
    mock_firestore.collection.return_value.find_nearest.return_value = mock_vq

    results = await retrieval_svc.retrieve("test query", top_k=5)
    assert len(results) == 5
    assert all(isinstance(r, DocumentChunk) for r in results)


@pytest.mark.asyncio
async def test_retrieve_empty_returns_empty(retrieval_svc, mock_firestore):
    mock_vq = AsyncMock()
    mock_vq.get = AsyncMock(return_value=[])
    mock_firestore.collection.return_value.find_nearest.return_value = mock_vq

    results = await retrieval_svc.retrieve("test query")
    assert results == []
