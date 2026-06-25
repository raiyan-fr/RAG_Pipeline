"""Tests for retrieval service."""
from __future__ import annotations

import asyncio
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


def test_retrieve_returns_top_k(retrieval_svc, mock_firestore):
    # KNN order is trusted directly (no rerank for single queries).
    # Firestore returns docs in cosine-similarity order; we take the first top_k.
    fake_docs = [_make_chunk_doc(i) for i in range(20)]
    mock_vq = AsyncMock()
    mock_vq.get = AsyncMock(return_value=fake_docs)
    mock_firestore.collection.return_value.find_nearest.return_value = mock_vq
    retrieval_svc._embedding_svc.embed_text = AsyncMock(return_value=[1.0] * 768)

    results = asyncio.run(retrieval_svc.retrieve("test query", top_k=5))
    assert len(results) == 5
    assert all(isinstance(r, DocumentChunk) for r in results)
    # KNN order preserved: first doc returned by Firestore is first result
    assert results[0].chunk_id == "chunk-0"


def test_retrieve_empty_returns_empty(retrieval_svc, mock_firestore):
    mock_vq = AsyncMock()
    mock_vq.get = AsyncMock(return_value=[])
    mock_firestore.collection.return_value.find_nearest.return_value = mock_vq

    results = asyncio.run(retrieval_svc.retrieve("test query"))
    assert results == []


def test_retrieve_handles_docs_without_embedding(retrieval_svc, mock_firestore):
    doc = _make_chunk_doc(1)
    payload = doc.to_dict.return_value
    payload["embedding"] = []

    mock_vq = AsyncMock()
    mock_vq.get = AsyncMock(return_value=[doc])
    mock_firestore.collection.return_value.find_nearest.return_value = mock_vq

    results = asyncio.run(retrieval_svc.retrieve("test query", top_k=1))
    assert len(results) == 1
    assert results[0].chunk_id == "chunk-1"


def test_store_chunk_raises_without_embedding(retrieval_svc):
    chunk = DocumentChunk(
        chunk_id="chunk-no-emb",
        doc_id="doc-1",
        text="No embedding",
        embedding=None,
        language="en",
        chunk_index=0,
        char_start=0,
        char_end=10,
        metadata={},
        created_at=datetime.utcnow(),
    )

    with patch("app.services.retrieval.Vector"):
        with pytest.raises(ValueError, match="has no embedding"):
            asyncio.run(retrieval_svc.store_chunk(chunk))


def test_store_chunk_persists_to_firestore(retrieval_svc, mock_firestore):
    chunk = DocumentChunk(
        chunk_id="chunk-1",
        doc_id="doc-1",
        text="Embedded text",
        embedding=[0.1] * 8,
        language="en",
        chunk_index=0,
        char_start=0,
        char_end=20,
        metadata={"title": "Test"},
        created_at=datetime.utcnow(),
    )

    asyncio.run(retrieval_svc.store_chunk(chunk))
    mock_firestore.collection.return_value.document.return_value.set.assert_awaited_once()
