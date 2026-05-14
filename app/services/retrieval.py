# app/services/retrieval.py
#
# Two-stage retrieval pipeline for scripture chunks.
#
# Stage 1 — KNN search (Firestore find_nearest):
#   Embeds the user query, then queries the `chunks` collection using
#   Firestore's native vector search (COSINE distance). Returns up to
#   max_retrieval_docs=20 candidates.
#
# Stage 2 — Dot-product rerank:
#   Re-scores each candidate using the dot product of the query embedding
#   and the stored chunk embedding, then returns only the top rerank_top_k=5.
#   The two-stage design lets KNN cast a wide net cheaply, then rerank precisely.
#
# store_chunk(chunk): persists a DocumentChunk to Firestore with embedding
#   as a Firestore Vector type (required for native KNN queries to work).

"""Firestore Vector Search retrieval with cosine-similarity reranking."""
from __future__ import annotations

import time
from typing import Any

from google.cloud.firestore_v1 import AsyncClient
from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
from google.cloud.firestore_v1.vector import Vector

from app.models.document import DocumentChunk
from app.services.embedding import EmbeddingService
from app.utils.logging import get_logger

logger = get_logger(__name__)


class RetrievalService:
    """Retrieve relevant scripture chunks via Firestore KNN + dot-product reranking."""

    def __init__(
        self,
        db: AsyncClient,
        embedding_svc: EmbeddingService,
        max_retrieval_docs: int = 20,
        rerank_top_k: int = 5,
    ) -> None:
        self._db = db
        self._embedding_svc = embedding_svc
        self._max_docs = max_retrieval_docs
        self._top_k = rerank_top_k

    async def retrieve(
        self,
        query: str,
        top_k: int | None = None,
        god: str | None = None,
    ) -> list[DocumentChunk]:
        """
        Embed query → KNN search (optionally filtered by god) → dot-product rerank → return top_k chunks.

        Args:
            query:  User query string.
            top_k:  Override default rerank_top_k if provided.
            god:    When set, narrows the vector search to chunks tagged with
                    this god name (e.g. "krishna", "shiva"). Requires a
                    composite Firestore index on (god ASC, embedding VECTOR).
                    When None, all chunks are searched.
        """
        top_k = top_k or self._top_k
        start = time.monotonic()

        query_embedding = await self._embedding_svc.embed_text(query)

        # Firestore vector KNN search — optionally pre-filter by god
        chunks_ref = self._db.collection("chunks")
        if god:
            chunks_ref = chunks_ref.where("god", "==", god)
            logger.info("retrieval_god_filter", god=god)
        vq = chunks_ref.find_nearest(
            vector_field="embedding",
            query_vector=Vector(query_embedding),
            distance_measure=DistanceMeasure.COSINE,
            limit=self._max_docs,
        )
        docs = await vq.get()

        if not docs:
            logger.info("retrieval_empty", query_len=len(query))
            return []

        # Rerank by dot-product between query embedding and chunk embedding
        scored: list[tuple[float, DocumentChunk]] = []
        for doc in docs:
            data = doc.to_dict()
            chunk_emb: list[float] = data.get("embedding", [])
            if chunk_emb:
                score = sum(q * c for q, c in zip(query_embedding, chunk_emb))
            else:
                score = 0.0
            chunk = DocumentChunk(
                chunk_id=data["chunk_id"],
                doc_id=data["doc_id"],
                text=data["text"],
                language=data.get("language", "unknown"),
                god=data.get("god"),
                scripture=data.get("scripture"),
                chunk_index=data.get("chunk_index", 0),
                char_start=data.get("char_start", 0),
                char_end=data.get("char_end", 0),
                metadata=data.get("metadata", {}),
                created_at=data.get("created_at"),
            )
            scored.append((score, chunk))

        scored.sort(key=lambda x: x[0], reverse=True)
        results = [chunk for _, chunk in scored[:top_k]]

        latency_ms = (time.monotonic() - start) * 1000
        logger.info(
            "retrieval_complete",
            query_len=len(query),
            candidates=len(docs),
            returned=len(results),
            latency_ms=round(latency_ms, 2),
        )
        return results

    async def store_chunk(self, chunk: DocumentChunk) -> None:
        """Persist a DocumentChunk to Firestore with its embedding as a Vector."""
        if chunk.embedding is None:
            raise ValueError(f"Chunk {chunk.chunk_id} has no embedding")

        data: dict[str, Any] = chunk.model_dump(exclude={"embedding", "created_at"})
        data["embedding"] = Vector(chunk.embedding)
        data["created_at"] = chunk.created_at

        await self._db.collection("chunks").document(chunk.chunk_id).set(data)
