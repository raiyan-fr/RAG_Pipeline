# app/dependencies.py
#
# Singleton service providers for FastAPI dependency injection.
# All services are created once and reused for the process lifetime.
#
# Services:
#   get_firestore_client()     — async Firestore client (harehare-ai DB)
#   get_language_config_service() — LanguageConfigService; must be loaded at startup via init_language_config()
#   get_embedding_service()    — EmbeddingService wrapping Vertex AI
#   get_retrieval_service()    — RetrievalService (KNN + rerank)
#   get_llm_service()          — LLMService (Gemini streaming)
#   get_chat_history_service() — ChatHistoryService (Firestore subcollection)
#
# init_vertex_ai() — called once in lifespan to init Vertex AI SDK.
# init_language_config() — async, must be awaited in lifespan before first request.

"""FastAPI dependency providers — all services are singletons."""
from __future__ import annotations

from functools import lru_cache

import vertexai
from google.cloud.firestore_v1 import AsyncClient

from app.config import get_settings
from app.services.chat_history import ChatHistoryService
from app.services.embedding import EmbeddingService
from app.services.language_config import LanguageConfigService
from app.services import chat_model_service
from app.services.llm import LLMService
from app.services.providers import ChatProvider, GeminiProvider, OpenRouterProvider
from app.services.retrieval import RetrievalService
from app.utils.logging import get_logger

logger = get_logger(__name__)

_firestore_client: AsyncClient | None = None
_language_config_service: LanguageConfigService | None = None
_ingestion_service = None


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


# ── Language config (NOT lru_cached — needs async init) ───────────────────────

def get_language_config_service() -> LanguageConfigService:
    """Return the language config singleton.

    NOTE: You must call `await init_language_config()` once at startup
    (inside the FastAPI lifespan) before this is usable.
    """
    global _language_config_service
    if _language_config_service is None:
        _language_config_service = LanguageConfigService(get_firestore_client())
    return _language_config_service


async def init_language_config() -> None:
    """Load language config from Firestore. Call once during app startup."""
    svc = get_language_config_service()
    await svc.load()


# ── Other services (unchanged pattern) ────────────────────────────────────────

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
    settings = get_settings()

    # Gemini is always available. OpenRouter is registered only when a key is
    # present, so until the key lands routing stays on Gemini even if a language
    # is configured for "glm" or a model override is selected in the panel.
    # Chat runs at vertex_chat_location ("global" — the only endpoint serving
    # Gemini 3 previews), decoupled from the regional vertexai.init() below.
    providers: dict[str, ChatProvider] = {
        "gemini": GeminiProvider(
            settings.vertex_chat_model,
            project=settings.google_cloud_project,
            location=settings.vertex_chat_location,
        ),
    }
    if settings.openrouter_api_key:
        # One OpenRouter client serves any model. Registered twice:
        #   "openrouter" — the generic instance. Drives BOTH the admin override
        #                  (model supplied per request) AND the "auto" default
        #                  route, where it falls back to its default model
        #                  (openrouter_chat_model = google/gemini-3.6-flash,
        #                  deliberately the same fast model as the Vertex path).
        #   "glm"        — the same client pinned to the GLM slug for the
        #                  per-language route (used when no override is active).
        openrouter = OpenRouterProvider(
            api_key=settings.openrouter_api_key,
            base_url=settings.openrouter_base_url,
            model=settings.openrouter_chat_model,
            referer=settings.openrouter_http_referer,
            title=settings.openrouter_app_title,
        )
        glm = OpenRouterProvider(
            api_key=settings.openrouter_api_key,
            base_url=settings.openrouter_base_url,
            model=settings.glm_model,
            referer=settings.openrouter_http_referer,
            title=settings.openrouter_app_title,
        )
        glm.name = "glm"
        providers["openrouter"] = openrouter
        providers["glm"] = glm

    glm_languages = tuple(
        tag.strip() for tag in settings.glm_languages.split(",") if tag.strip()
    )

    # The configured default provider ("openrouter") needs OpenRouter to be
    # registered; if the key is absent, fall back to the always-present Vertex
    # "gemini" provider so chat never has a dangling default.
    default_provider = settings.default_chat_provider
    if default_provider not in providers:
        logger.warning(
            "default_chat_provider_unavailable_falling_back",
            wanted=default_provider, using="gemini",
        )
        default_provider = "gemini"

    async def _resolve_model_override() -> dict | None:
        """Read the live admin-panel model selection (None ⇒ per-language auto)."""
        return await chat_model_service.resolve_active_model(get_firestore_client())

    # Suggestion chips: run natively on Vertex when configured (lower latency), else
    # via OpenRouter. Pick the right model slug for the chosen provider — Vertex
    # wants a bare model id, OpenRouter wants the "google/…" gateway slug. If Vertex
    # is requested it is always available (the "gemini" provider is always present).
    suggestions_provider = settings.suggestions_provider.strip().lower()
    if suggestions_provider == "vertex":
        suggestions_model_slug = settings.vertex_suggestions_model
    else:
        suggestions_provider = "openrouter"
        suggestions_model_slug = settings.openrouter_suggestions_model

    return LLMService(
        providers=providers,
        language_config=get_language_config_service(),
        suggestions_model_slug=suggestions_model_slug,
        default_provider=settings.default_chat_provider,
        reasoning_effort=settings.llm_reasoning_effort,
        glm_languages=glm_languages,
        vertex_provider="gemini",
        suggestions_provider=suggestions_provider,
        model_override_resolver=_resolve_model_override,
        aux_model_resolver=lambda slot: chat_model_service.resolve_active_model(
            get_firestore_client(), slot
        ),
    )


@lru_cache
def get_ingestion_service():
    global _ingestion_service
    if _ingestion_service is None:
        from app.services.ingestion import IngestionService
        from app.services.embedding import EmbeddingService
        from app.services.retrieval import RetrievalService
        from app.config import get_settings
        settings = get_settings()
        db = get_firestore_client()
        emb = EmbeddingService(model_name=settings.vertex_embedding_model)
        ret = RetrievalService(db, emb)
        _ingestion_service = IngestionService(
            db, emb, ret,
            settings.chunk_size, settings.chunk_overlap,
        )
    return _ingestion_service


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
