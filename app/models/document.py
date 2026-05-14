# app/models/document.py
#
# Core data models for ingested documents and their chunks.
#
# DocumentChunk: a single embedded slice of scripture text.
#   Stored in Firestore `chunks/{chunk_id}`.
#   `embedding` field is a list[float] (768-dim); stored as Firestore Vector type
#   by RetrievalService.store_chunk() to enable native KNN queries.
#
# Document: metadata record for the parent document.
#   Stored in Firestore `documents/{doc_id}`.
#   status: "processing" → "ready" | "error" (updated by IngestionService).
#   total_chunks is set at completion; 0 during processing.

"""Firestore document and chunk data models."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


class DocumentChunk(BaseModel):
    """A single embedded chunk of a scripture document."""

    chunk_id: str
    doc_id: str
    text: str
    embedding: Optional[list[float]] = None
    language: str
    god: Optional[str] = None        # e.g. "krishna", "shiva", "vishnu"
    scripture: Optional[str] = None  # e.g. "bhagavad_gita", "mahabharata"
    chunk_index: int
    char_start: int
    char_end: int
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=datetime.utcnow)


class Document(BaseModel):
    """Metadata record for an ingested document."""

    doc_id: str
    title: str
    source: str
    language: str
    total_chunks: int = 0
    status: str = "processing"  # processing | ready | error
    error_message: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    metadata: dict[str, Any] = Field(default_factory=dict)
