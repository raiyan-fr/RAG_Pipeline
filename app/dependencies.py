"""FastAPI dependency providers — all services are singletons."""
from __future__ import annotations

from functools import lru_cache

import vertexai
from google.cloud.firestore_v1 import AsyncClient

from app.config import get_settings
from app.services.chat_history import ChatHistoryService
from app.services.embedding import EmbeddingService
from app.services.ingestion import IngestionService
from app.services.llm import LLMService
from app.services.retrieval import RetrievalService

_firestore_client: AsyncClient | None = None


def get_firestore_client() -> AsyncClient:
    """Return (or lazily create) the singleton async Firestore client."""
    global _firestore_client
    if _firestore_client is None:
        settings = get_settings()
        _firestore_client = AsyncClient(
            project=settings.google_cloud_project,
            database=settings.firestore_ai_database,
        )
    return _firestore_client


@lru_cache
def get_embedding_service() -> EmbeddingService:
    return EmbeddingService(get_settings().vertex_embedding_model)


@lru_cache
def get_retrieval_service() -> RetrievalService:
    settings = get_settings()
    return RetrievalService(
        db=get_firestore_client(),
        embedding_svc=get_embedding_service(),
        max_retrieval_docs=settings.max_retrieval_docs,
        rerank_top_k=settings.rerank_top_k,
    )


@lru_cache
def get_llm_service() -> LLMService:
    return LLMService(get_settings().vertex_llm_model)


@lru_cache
def get_ingestion_service() -> IngestionService:
    settings = get_settings()
    return IngestionService(
        db=get_firestore_client(),
        embedding_svc=get_embedding_service(),
        retrieval_svc=get_retrieval_service(),
        chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap,
    )


@lru_cache
def get_chat_history_service() -> ChatHistoryService:
    return ChatHistoryService(
        db=get_firestore_client(),
        max_turns=get_settings().max_history_turns,
    )


def init_vertex_ai() -> None:
    """Initialize Vertex AI SDK — call once at startup."""
    settings = get_settings()
    vertexai.init(
        project=settings.google_cloud_project,
        location=settings.google_cloud_region,
    )
