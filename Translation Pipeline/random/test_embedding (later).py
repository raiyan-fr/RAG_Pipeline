"""Tests for embedding pipeline — corpus chunking, Firestore upsert, and end-to-end flow."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime
# from pathlib import PathW
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from embedding import (
    EmbeddingChunker,
    EmbeddingConfig,
    CorpusReader,
    FirestoreVectorStore,
    VertexAIEmbedder,
    EmbeddingPipeline,
)


# ═══════════════════════════════════════════════════════════════
#  FIXTURES
# ═══════════════════════════════════════════════════════════════

@pytest.fixture
def config():
    return EmbeddingConfig(
        corpus_folder="test_corpus",
        provider="vertexai",
        embed_chunk_size=100,
        embed_chunk_overlap=20,
        dry_run=False,
        log_level="WARNING",
    )


@pytest.fixture
def mock_firestore():
    db = AsyncMock()
    db.collection.return_value.document.return_value.set = AsyncMock()
    return db


@pytest.fixture
def mock_logger():
    logger = MagicMock()
    return logger


@pytest.fixture
def chunker(config, mock_logger):
    return EmbeddingChunker(config, mock_logger)


@pytest.fixture
def store(mock_firestore, mock_logger):
    return FirestoreVectorStore(
        db=mock_firestore,
        collection_name="chunks",
        logger=mock_logger,
    )


@pytest.fixture
def sample_corpus(tmp_path):
    """Create a minimal translated_corpus/ folder for testing."""
    corpus_dir = tmp_path / "translated_corpus"
    corpus_dir.mkdir()

    # Create a translation file
    text = (
        "═══ Chapter 1 ═══\n"
        "Arjuna said to Lord Krishna, I see my own kinsmen gathered here.\n"
        "Krishna replied: Do not grieve, for the soul is eternal.\n"
        "\n"
        "═══ Chapter 2 ═══\n"
        "The Supreme Lord said: While you speak words of wisdom, "
        "you grieve for those who should not be grieved for.\n"
    )
    (corpus_dir / "krishna_gita_english.txt").write_text(text, encoding="utf-8")

    # Create metadata
    meta = {
        "god": "krishna",
        "book": "gita",
        "source_file": "krishna_gita.pdf",
        "source_language": "sa",
        "model": "gpt-4.1-mini",
    }
    (corpus_dir / "krishna_gita_metadata.json").write_text(
        json.dumps(meta), encoding="utf-8"
    )

    return corpus_dir


# ═══════════════════════════════════════════════════════════════
#  CORPUS READER TESTS
# ═══════════════════════════════════════════════════════════════

def test_reader_discovers_translation_files(sample_corpus):
    config = EmbeddingConfig(
        corpus_folder=str(sample_corpus),
        languages=["english"],
    )
    reader = CorpusReader(config, MagicMock())
    files = reader.discover_files()

    assert len(files) == 1
    assert files[0]["god"] == "krishna"
    assert files[0]["book"] == "gita"
    assert files[0]["language"] == "english"
    assert files[0]["metadata"]["source_language"] == "sa"


def test_reader_returns_empty_for_missing_folder():
    config = EmbeddingConfig(corpus_folder="/nonexistent/path")
    reader = CorpusReader(config, MagicMock())
    files = reader.discover_files()
    assert files == []


def test_reader_ignores_languages_not_in_config(sample_corpus):
    config = EmbeddingConfig(
        corpus_folder=str(sample_corpus),
        languages=["hindi"],  # no hindi file exists
    )
    reader = CorpusReader(config, MagicMock())
    files = reader.discover_files()
    assert files == []


# ═══════════════════════════════════════════════════════════════
#  CHUNKER TESTS
# ═══════════════════════════════════════════════════════════════

def test_chunker_splits_text_into_chunks(chunker):
    text = "First sentence. " * 20  # ~320 chars
    chunks = chunker.chunk_file(text, "krishna", "gita", "english")

    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk["god"] == "krishna"
        assert chunk["book"] == "gita"
        assert chunk["language"] == "english"
        assert "text" in chunk
        assert "chunk_id" in chunk
        assert "checksum" in chunk


def test_chunker_extracts_chapter_headers(chunker):
    text = (
        "═══ Chapter 1 ═══\n"
        "Some text for chapter one. " * 5 + "\n"
        "═══ Chapter 2 ═══\n"
        "Some text for chapter two. " * 5 + "\n"
    )
    chunks = chunker.chunk_file(text, "krishna", "gita", "english")

    # Chapter headers should be stripped from text
    for chunk in chunks:
        assert "═══" not in chunk["text"]

    # Early chunks should be tagged as Chapter 1
    assert chunks[0]["chapter"] == "Chapter 1"


def test_chunker_returns_empty_for_whitespace_only(chunker):
    chunks = chunker.chunk_file("   \n\n   ", "krishna", "gita", "english")
    assert chunks == []


def test_chunker_generates_unique_chunk_ids(chunker):
    text = "A sentence. " * 50
    chunks = chunker.chunk_file(text, "krishna", "gita", "english")
    ids = [c["chunk_id"] for c in chunks]
    assert len(ids) == len(set(ids)), "chunk_ids should be unique"


def test_chunker_small_text_returns_single_chunk(chunker):
    text = "Short text."
    chunks = chunker.chunk_file(text, "shiva", "purana", "hindi")
    assert len(chunks) == 1
    assert chunks[0]["god"] == "shiva"


def test_chunker_respects_devanagari_sentence_boundaries():
    config = EmbeddingConfig(embed_chunk_size=80, embed_chunk_overlap=10)
    chunker = EmbeddingChunker(config, MagicMock())
    text = "प्रथम वाक्य। द्वितीय वाक्य। तृतीय वाक्य। चतुर्थ वाक्य। पञ्चम वाक्य।"
    chunks = chunker.chunk_file(text, "krishna", "gita", "sanskrit")

    # Should break at danda (।) not mid-word
    for chunk in chunks:
        # Each chunk should end at a danda or be the last chunk
        stripped = chunk["text"].rstrip()
        if chunk != chunks[-1]:
            assert stripped.endswith("।") or stripped.endswith("."), \
                f"Chunk should end at sentence boundary: '{stripped[-20:]}'"


# ═══════════════════════════════════════════════════════════════
#  FIRESTORE VECTOR STORE TESTS
# ═══════════════════════════════════════════════════════════════

def test_store_upserts_to_firestore(store, mock_firestore):
    chunk_data = {
        "chunk_id": "krishna_gita_english_0001",
        "text": "Arjuna said to Lord Krishna",
        "god": "krishna",
        "book": "gita",
        "language": "english",
        "chapter": "Chapter 1",
        "char_offset": 0,
        "checksum": "abc123",
    }
    embedding = [0.1] * 768

    with patch("embedding.Vector") as MockVector:
        MockVector.side_effect = lambda x: x  # pass through
        asyncio.run(store.upsert(chunk_data, embedding))

    # Verify Firestore was called
    mock_firestore.collection.assert_called_with("chunks")
    mock_firestore.collection.return_value.document.assert_called_with(
        "krishna_gita_english_0001"
    )
    mock_firestore.collection.return_value.document.return_value.set.assert_awaited_once()

    # Verify the document structure
    call_args = mock_firestore.collection.return_value.document.return_value.set.call_args
    doc = call_args[0][0]
    assert doc["chunk_id"] == "krishna_gita_english_0001"
    assert doc["doc_id"] == "krishna_gita"
    assert doc["text"] == "Arjuna said to Lord Krishna"
    assert doc["language"] == "english"
    assert doc["metadata"]["god"] == "krishna"
    assert doc["metadata"]["book"] == "gita"
    assert doc["metadata"]["chapter"] == "Chapter 1"


def test_store_tracks_count(store):
    chunk_data = {
        "chunk_id": "test_0001",
        "text": "test",
        "god": "test",
        "book": "test",
        "language": "en",
        "chapter": None,
        "char_offset": 0,
        "checksum": "x",
    }
    with patch("embedding.Vector", side_effect=lambda x: x):
        asyncio.run(store.upsert(chunk_data, [0.1] * 10))
        asyncio.run(store.upsert(chunk_data, [0.1] * 10))

    assert store.count == 2


def test_store_falls_back_to_jsonl_when_no_firestore(tmp_path, mock_logger):
    """When Firestore is unavailable, should write to JSONL fallback."""
    os.chdir(tmp_path)
    store = FirestoreVectorStore(db=None, logger=mock_logger)
    # Force fallback by disabling Firestore
    store._firestore_available = False

    chunk_data = {
        "chunk_id": "test_0001",
        "text": "fallback text",
        "god": "krishna",
        "book": "gita",
        "language": "english",
        "chapter": "Chapter 1",
        "char_offset": 0,
        "checksum": "abc",
    }
    asyncio.run(store.upsert(chunk_data, [0.1] * 768))

    fallback_file = tmp_path / "vectors_fallback.jsonl"
    assert fallback_file.exists()
    record = json.loads(fallback_file.read_text().strip())
    assert record["chunk_id"] == "test_0001"
    assert record["doc_id"] == "krishna_gita"


def test_store_delete_by_doc_id(store, mock_firestore):
    """Test deleting all chunks for a doc_id before re-ingestion."""
    mock_doc = AsyncMock()
    mock_doc.reference.delete = AsyncMock()

    # Mock the stream to return 3 docs
    async def fake_stream():
        for _ in range(3):
            yield mock_doc

    mock_firestore.collection.return_value.where.return_value.stream = fake_stream

    deleted = asyncio.run(store.delete_by_doc_id("krishna_gita"))
    assert deleted == 3


def test_store_batch_upsert(store):
    items = [
        (
            {"chunk_id": f"test_{i}", "text": f"text {i}", "god": "g",
             "book": "b", "language": "en", "chapter": None,
             "char_offset": 0, "checksum": "x"},
            [0.1] * 10,
        )
        for i in range(5)
    ]
    with patch("embedding.Vector", side_effect=lambda x: x):
        asyncio.run(store.upsert_batch(items))
    assert store.count == 5


# ═══════════════════════════════════════════════════════════════
#  DOCUMENT SCHEMA COMPATIBILITY TEST
# ═══════════════════════════════════════════════════════════════

def test_firestore_document_matches_retrieval_service_schema(store, mock_firestore):
    """
    CRITICAL: The document we write must be readable by RetrievalService.
    RetrievalService.retrieve() expects these fields from doc.to_dict():
        chunk_id, doc_id, text, embedding, language,
        chunk_index, char_start, char_end, metadata, created_at
    """
    chunk_data = {
        "chunk_id": "krishna_gita_english_0005",
        "text": "The soul is eternal and indestructible.",
        "god": "krishna",
        "book": "gita",
        "language": "english",
        "chapter": "Chapter 2",
        "char_offset": 500,
        "checksum": "def456",
        "source_file": "krishna_gita_english.txt",
        "source_language": "sa",
        "model_used": "gpt-4.1-mini",
    }
    embedding = [0.5] * 768

    with patch("embedding.Vector", side_effect=lambda x: x):
        asyncio.run(store.upsert(chunk_data, embedding))

    call_args = mock_firestore.collection.return_value.document.return_value.set.call_args
    doc = call_args[0][0]

    # Verify ALL fields that RetrievalService reads
    required_fields = [
        "chunk_id", "doc_id", "text", "embedding", "language",
        "chunk_index", "char_start", "char_end", "metadata", "created_at"
    ]
    for field in required_fields:
        assert field in doc, f"Missing field: {field}"

    assert doc["chunk_id"] == "krishna_gita_english_0005"
    assert doc["doc_id"] == "krishna_gita"
    assert doc["language"] == "english"
    assert isinstance(doc["chunk_index"], int)
    assert isinstance(doc["char_start"], int)
    assert isinstance(doc["char_end"], int)
    assert doc["char_end"] > doc["char_start"]
    assert isinstance(doc["metadata"], dict)
    assert isinstance(doc["created_at"], datetime)

    # Verify metadata has the fields RAG filtering needs
    assert doc["metadata"]["god"] == "krishna"
    assert doc["metadata"]["book"] == "gita"

    # Verify metadata has fields LLMService._build_context() reads
    # Without these, every chunk shows as "Scripture" in the Gemini prompt
    assert "title" in doc["metadata"], "Missing 'title' — LLMService needs this"
    assert doc["metadata"]["title"] == "Bhagavad Gita"
    assert "chapter" in doc["metadata"]
    assert "verse" in doc["metadata"]  # can be empty but must exist


# ═══════════════════════════════════════════════════════════════
#  EMBEDDING PIPELINE INTEGRATION TESTS
# ═══════════════════════════════════════════════════════════════

def test_pipeline_dry_run_skips_embedding(sample_corpus):
    """Dry run should discover and chunk but not call embedding API."""
    config = EmbeddingConfig(
        corpus_folder=str(sample_corpus),
        languages=["english"],
        embed_chunk_size=100,
        dry_run=True,
        log_level="WARNING",
    )

    with patch.object(VertexAIEmbedder, "embed_batch") as mock_embed:
        pipeline = EmbeddingPipeline(config)
        asyncio.run(pipeline.run())
        mock_embed.assert_not_called()


def test_pipeline_processes_corpus_end_to_end(sample_corpus, mock_firestore):
    """Full pipeline: discover → chunk → embed → upsert."""
    config = EmbeddingConfig(
        corpus_folder=str(sample_corpus),
        languages=["english"],
        embed_chunk_size=100,
        embed_chunk_overlap=20,
        log_level="WARNING",
    )

    fake_embeddings = [[0.1] * 768] * 20  # enough for any number of chunks

    with patch.object(VertexAIEmbedder, "embed_batch",
                      new_callable=AsyncMock, return_value=fake_embeddings):
        pipeline = EmbeddingPipeline(config)
        # Inject mock Firestore
        pipeline.store = FirestoreVectorStore(
            db=mock_firestore, logger=MagicMock()
        )
        asyncio.run(pipeline.run())

    # Verify chunks were written to Firestore
    assert pipeline.store.count > 0
    mock_firestore.collection.return_value.document.return_value.set.assert_awaited()
