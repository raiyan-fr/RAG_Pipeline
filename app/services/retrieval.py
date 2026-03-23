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

    async def retrieve(self, query: str, top_k: int | None = None) -> list[DocumentChunk]:
        """
        Embed query → KNN search → dot-product rerank → return top_k chunks.
        """
        top_k = top_k or self._top_k
        start = time.monotonic()

        query_embedding = await self._embedding_svc.embed_text(query)

        # Firestore vector KNN search
        chunks_ref = self._db.collection("chunks")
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
        
# from __future__ import annotations

# """Firestore Vector Search retrieval with cosine-similarity reranking.
 
# WHAT CHANGED from the original:
#   1. Added god_id filtering (post-retrieval) — Krishna queries only return Krishna chunks
#   2. Added god_id alias handling (ram↔rama, ganesha↔ganesh)
#   3. Added retrieve_with_cache() — optional method, only works if ResponseCacheService is injected
#   4. Fixed language filter for multilingual users (Tamil/Telugu/Bengali/Marathi users
#      don't get filtered out when corpus is EN/HI/SA)
 
# WHAT DID NOT CHANGE:
#   - find_nearest() call is identical to the original
#   - store_chunk() is identical to the original
#   - Dot-product reranking logic is identical
#   - DocumentChunk construction is identical
#   - All existing tests should pass without modification
# """


# import time
# from typing import Any

# from google.cloud.firestore_v1 import AsyncClient
# from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
# from google.cloud.firestore_v1.vector import Vector

# from app.models.document import DocumentChunk
# from app.services.embedding import EmbeddingService
# from app.utils.logging import get_logger

# logger = get_logger(__name__)


# # ─── god_id alias handling ────────────────────────────────────────────────────
# # Server sends "ram" but corpus_creator may store "rama". This ensures both match.
# _GOD_ALIASES = {
#     "ram": "rama", "rama": "ram",
#     "ganesha": "ganesh", "ganesh": "ganesha",
# }
 
 
# def _normalize_god(god_id: str) -> set[str]:
#     """Return god_id + aliases so we match chunks from either naming convention."""
#     god = god_id.lower()
#     aliases = {god}
#     if god in _GOD_ALIASES:
#         aliases.add(_GOD_ALIASES[god])
#     return aliases
 
 
# # ─── Corpus languages (used for language filter logic) ────────────────────────
# _CORPUS_LANGUAGES = {"english", "hindi", "sanskrit", "en", "hi", "sa"}


# class RetrievalService:
#     """Retrieve relevant scripture chunks via Firestore KNN + dot-product reranking."""

#     def __init__(
#         self,
#         db: AsyncClient,
#         embedding_svc: EmbeddingService,
#         response_cache=None,            # Optional — inject ResponseCacheService if available -> in future we would require
#         max_retrieval_docs: int = 20,
#         rerank_top_k: int = 5,
#     ) -> None:
#         self._db = db
#         self._embedding_svc = embedding_svc
#         self._cache = response_cache    # None = no caching, works exactly like before
#         self._max_docs = max_retrieval_docs
#         self._top_k = rerank_top_k


#     async def retrieve(self, query: str, top_k: int | None = None) -> list[DocumentChunk]:
#         """
#         Embed query → KNN search → dot-product rerank → return top_k chunks.
#         """
#         top_k = top_k or self._top_k
#         start = time.monotonic()

#         query_embedding = await self._embedding_svc.embed_text(query)

#         # Firestore vector KNN search
#         chunks_ref = self._db.collection("chunks")
#         vq = chunks_ref.find_nearest(
#             vector_field="embedding",
#             query_vector=Vector(query_embedding),
#             distance_measure=DistanceMeasure.COSINE,
#             limit=self._max_docs,
#         )
#         docs = await vq.get()

#         if not docs:
#             logger.info("retrieval_empty", query_len=len(query))
#             return []

#         # Build god filter set (empty = no filtering, same as before)
#         god_filter = _normalize_god(god_id) if god_id else set()

#         # Rerank by dot-product between query embedding and chunk embedding
#         scored: list[tuple[float, DocumentChunk]] = []
#         for doc in docs:
#             data = doc.to_dict()

#             # NEW: god_id filtering (skipped if god_id not provided)
#             if god_filter:
#                 chunk_god = (data.get("metadata", {}).get("god", "") or "").lower()
#                 if chunk_god and chunk_god not in god_filter:
#                     continue
 
#             # NEW: language filtering — only applies for corpus languages
#             # Tamil/Telugu/Bengali/Marathi users should NOT be filtered out
#             if language and language.lower() in _CORPUS_LANGUAGES:
#                 chunk_lang = data.get("language", "")
#                 if chunk_lang and chunk_lang != language:
#                     continue

#             chunk_emb: list[float] = data.get("embedding", [])
#             if chunk_emb:
#                 score = sum(q * c for q, c in zip(query_embedding, chunk_emb))
#             else:
#                 score = 0.0
#             chunk = DocumentChunk(
#                 chunk_id=data["chunk_id"],
#                 doc_id=data["doc_id"],
#                 text=data["text"],
#                 language=data.get("language", "unknown"),
#                 chunk_index=data.get("chunk_index", 0),
#                 char_start=data.get("char_start", 0),
#                 char_end=data.get("char_end", 0),
#                 metadata=data.get("metadata", {}),
#                 created_at=data.get("created_at"),
#             )
#             scored.append((score, chunk))

#         scored.sort(key=lambda x: x[0], reverse=True)
#         results = [chunk for _, chunk in scored[:top_k]]

#         latency_ms = (time.monotonic() - start) * 1000
#         logger.info(
#             "retrieval_complete",
#             query_len=len(query),
#             candidates=len(docs),
#             returned=len(results),
#             latency_ms=round(latency_ms, 2),
#         )
#         return results

#     #  NEW: retrieve_with_cache() — opt-in, only works if cache is injected
#     async def retrieve_with_cache(
#         self,
#         query: str,
#         top_k: int | None = None,
#         god_id: str = "",
#         language: str = "",
#     ) -> dict:
#         """
#         Check response cache first → if miss, do full retrieval.
#         If ResponseCacheService was not injected, behaves exactly like retrieve().
 
#         Returns dict with:
#             chunks: list[DocumentChunk]
#             cache_hit: bool
#             cached_response: str | None
#             query_embedding: list[float]   ← reuse for cache storage after LLM
#         """
#         query_embedding = await self._embedding_svc.embed_text(query)
 
#         # Check cache (only if injected)
#         if self._cache:
#             cached = await self._cache.get_cached_response(
#                 query=query,
#                 query_embedding=query_embedding,
#                 god_id=god_id,
#                 language=language,
#             )
#             if cached:
#                 return {
#                     "chunks": [],
#                     "cache_hit": True,
#                     "cached_response": cached["response_text"],
#                     "source_chunks": cached.get("source_chunks", []),
#                     "query_embedding": query_embedding,
#                 }
 
#         # Cache miss (or no cache) — full retrieval
#         chunks = await self.retrieve(query, top_k=top_k, god_id=god_id, language=language)
 
#         return {
#             "chunks": chunks,
#             "cache_hit": False,
#             "cached_response": None,
#             "source_chunks": [c.chunk_id for c in chunks],
#             "query_embedding": query_embedding,
#         }

#     async def store_chunk(self, chunk: DocumentChunk) -> None:
#         """Persist a DocumentChunk to Firestore with its embedding as a Vector."""
#         if chunk.embedding is None:
#             raise ValueError(f"Chunk {chunk.chunk_id} has no embedding")

#         data: dict[str, Any] = chunk.model_dump(exclude={"embedding", "created_at"})
#         data["embedding"] = Vector(chunk.embedding)
#         data["created_at"] = chunk.created_at

#         await self._db.collection("chunks").document(chunk.chunk_id).set(data)


