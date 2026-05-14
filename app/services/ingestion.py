# app/services/ingestion.py
#
# Full scripture ingestion pipeline: clean → chunk → embed → store.
#
# ingest_document() steps:
#   1. Create a `documents/{doc_id}` record in Firestore with status="processing"
#   2. clean_scripture_text() — strip page numbers, decorative headers, NFC normalize
#   3. ScriptureChunker.chunk_text() — shloka-aware chunking into ~512-token windows
#   4. EmbeddingService.embed_batch() — Vertex AI batched embedding (768-dim)
#   5. RetrievalService.store_chunk() — persist each chunk as Firestore Vector doc
#   6. Update document status to "ready" (or "error" on any failure)
#
# On failure: status is set to "error" with error_message; partial chunks may exist.
# Language: if language="auto", detect_language() sniffs the cleaned text.
# Document IDs are random UUIDs; chunk IDs are also random UUIDs per chunk.

"""End-to-end document ingestion pipeline: text → chunks → embeddings → Firestore."""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from google.cloud.firestore_v1 import AsyncClient

from app.models.document import Document, DocumentChunk
from app.services.embedding import EmbeddingService
from app.services.retrieval import RetrievalService
from app.utils.chunking import ScriptureChunker
from app.utils.logging import get_logger
from app.utils.text_utils import clean_scripture_text, detect_language

logger = get_logger(__name__)


class IngestionService:
    """Orchestrates the full document ingestion pipeline."""

    def __init__(
        self,
        db: AsyncClient,
        embedding_svc: EmbeddingService,
        retrieval_svc: RetrievalService,
        chunk_size: int = 512,
        chunk_overlap: int = 64,
    ) -> None:
        self._db = db
        self._embedding_svc = embedding_svc
        self._retrieval_svc = retrieval_svc
        self._chunker = ScriptureChunker(chunk_size, chunk_overlap)

    async def ingest_document(
        self,
        title: str,
        text: str,
        source: str,
        language: str = "auto",
        metadata: dict[str, Any] | None = None,
    ) -> Document:
        """
        Full pipeline: clean → chunk → embed → store.
        Returns the final Document record.
        """
        doc_id = str(uuid.uuid4())
        metadata = metadata or {}
        start = time.monotonic()

        detected_lang = language if language != "auto" else detect_language(text)
        doc = Document(
            doc_id=doc_id,
            title=title,
            source=source,
            language=detected_lang,
            metadata=metadata,
        )

        # Persist initial record
        await self._db.collection("documents").document(doc_id).set(
            doc.model_dump()
        )
        logger.info("ingestion_started", doc_id=doc_id, title=title)

        try:
            # 1. Clean
            cleaned = clean_scripture_text(text)

            # 2. Chunk
            chunk_meta = {"title": title, "source": source, **metadata}
            raw_chunks = self._chunker.chunk_text(cleaned, chunk_meta)
            logger.info("chunking_complete", doc_id=doc_id, chunks=len(raw_chunks))

            # 3. Batch embed
            texts = [c["text"] for c in raw_chunks]
            embeddings = await self._embedding_svc.embed_batch(texts)
            logger.info("embedding_complete", doc_id=doc_id, chunks=len(embeddings))

            # 4. Store chunks — propagate god/scripture from doc-level metadata
            god = metadata.get("god") or None
            scripture = metadata.get("scripture") or None
            for raw, emb in zip(raw_chunks, embeddings):
                chunk = DocumentChunk(
                    chunk_id=raw["chunk_id"],
                    doc_id=doc_id,
                    text=raw["text"],
                    embedding=emb,
                    language=raw["language"],
                    god=god,
                    scripture=scripture,
                    chunk_index=raw["chunk_index"],
                    char_start=raw["char_start"],
                    char_end=raw["char_end"],
                    metadata=raw["metadata"],
                )
                await self._retrieval_svc.store_chunk(chunk)

            # 5. Update document status
            doc.status = "ready"
            doc.total_chunks = len(raw_chunks)
            doc.updated_at = datetime.utcnow()
            await self._db.collection("documents").document(doc_id).update(
                {
                    "status": "ready",
                    "total_chunks": doc.total_chunks,
                    "updated_at": doc.updated_at,
                }
            )

            latency_ms = (time.monotonic() - start) * 1000
            logger.info(
                "ingestion_complete",
                doc_id=doc_id,
                total_chunks=doc.total_chunks,
                latency_ms=round(latency_ms, 2),
            )
            return doc

        except Exception as exc:
            logger.error("ingestion_failed", doc_id=doc_id, error=str(exc))
            await self._db.collection("documents").document(doc_id).update(
                {"status": "error", "error_message": str(exc)}
            )
            doc.status = "error"
            doc.error_message = str(exc)
            return doc
