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
