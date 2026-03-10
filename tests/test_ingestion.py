"""Tests for chunking and ingestion pipeline."""
from __future__ import annotations

import pytest

from app.utils.chunking import ScriptureChunker
from app.utils.text_utils import detect_language, is_devanagari, normalize_text


def test_chunk_english_text():
    chunker = ScriptureChunker(chunk_size=50, chunk_overlap=10)
    text = "This is a test. " * 30
    chunks = chunker.chunk_text(text, {"title": "Test"})
    assert len(chunks) > 1
    assert all(c["text"] for c in chunks)
    assert all(c["chunk_id"] for c in chunks)


def test_chunk_devanagari_shloka():
    chunker = ScriptureChunker(chunk_size=100, chunk_overlap=10)
    text = "कर्मण्येवाधिकारस्ते मा फलेषु कदाचन। ॥ मा कर्मफलहेतुर्भूर्मा ते सङ्गोऽस्त्वकर्मणि ॥"
    chunks = chunker.chunk_text(text, {"title": "Bhagavad Gita", "chapter": "2", "verse": "47"})
    assert len(chunks) >= 1
    assert chunks[0]["metadata"]["title"] == "Bhagavad Gita"


def test_chunk_overlap():
    chunker = ScriptureChunker(chunk_size=30, chunk_overlap=10)
    text = ("The eternal soul is never born nor ever dies. " * 20)
    chunks = chunker.chunk_text(text, {"title": "Gita"})
    # Verify metadata preserved
    assert all(c["metadata"]["title"] == "Gita" for c in chunks)


def test_normalize_devanagari():
    text = "कृष्ण"  # NFC
    result = normalize_text(text)
    assert result == "कृष्ण"


def test_is_devanagari_true():
    assert is_devanagari("यह हिंदी है") is True


def test_is_devanagari_false():
    assert is_devanagari("This is English") is False
