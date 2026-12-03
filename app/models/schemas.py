# app/models/schemas.py
#
# Pydantic models for the WebSocket protocol and HTTP API.
#
# WebSocket protocol messages (used by chat.py):
#   WSAuthMessage   — { type: "auth", api_key: "..." }
#   WSQueryMessage  — { query, session_id }
#   WSTokenMessage  — { type: "token", content: "..." }  ← server streams many of these
#   WSSourcesMessage — { type: "sources", sources: [SourceReference] }
#   WSDoneMessage   — { type: "done" }
#   WSErrorMessage  — { type: "error", message: "..." }
#
# HTTP schemas:
#   IngestTextRequest / IngestResponse — for /admin/ingest/text
#   DocumentListItem / DocumentDetail  — for /admin/documents
#   HealthResponse                     — for /health and /ready

"""Pydantic schemas for WebSocket messages and HTTP API requests/responses."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


# ── WebSocket protocol ────────────────────────────────────────────────────────

class WSAuthMessage(BaseModel):
    type: Literal["auth"] = "auth"
    api_key: str


class WSQueryMessage(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    session_id: str = Field(..., min_length=1, max_length=128)


class WSTokenMessage(BaseModel):
    type: Literal["token"] = "token"
    content: str


class SourceReference(BaseModel):
    chunk_id: str
    title: str
    language: str
    excerpt: str
    god: str = ""
    book: str = ""


class WSSourcesMessage(BaseModel):
    type: Literal["sources"] = "sources"
    sources: list[SourceReference]


class WSDoneMessage(BaseModel):
    type: Literal["done"] = "done"
    # Base stage of the reply (e.g. "practice"): the app offers reminder time chips on it.
    stage: Optional[str] = None
    # Win trophies: set only on the reply that celebrates a solved problem.
    # {"line", "lang", "god", "topic", "solved_on", "days"}. None on every other reply.
    trophy: Optional[dict] = None


class WSSuggestionsMessage(BaseModel):
    type: Literal["suggestions"] = "suggestions"
    suggestions: list[str]


class WSCorrectionMessage(BaseModel):
    """Sent after 'done' when the post-stream sanitizer strips a forbidden citation.
    The client should replace the full AI message text with this corrected version."""
    type: Literal["correction"] = "correction"
    text: str


class WSErrorMessage(BaseModel):
    type: Literal["error"] = "error"
    message: str


# ── HTTP ingestion API ────────────────────────────────────────────────────────

class IngestTextRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    source: str = Field(..., min_length=1, max_length=500)
    text_content: str = Field(..., min_length=10)
    language: str = "auto"
    metadata: dict[str, Any] = Field(default_factory=dict)


class IngestResponse(BaseModel):
    doc_id: str
    status: str
    message: str


class DocumentListItem(BaseModel):
    doc_id: str
    title: str
    source: str
    language: str
    total_chunks: int
    status: str
    created_at: datetime


class DocumentDetail(DocumentListItem):
    error_message: Optional[str] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime


# ── Health ────────────────────────────────────────────────────────────────────

class HealthResponse(BaseModel):
    status: str
    version: str
    checks: dict[str, str]
