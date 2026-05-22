# app/config.py
#
# All configuration for the RAG engine via Pydantic BaseSettings.
# Values are read from environment variables or .env file (local dev only).
#
# Key settings:
#   - google_cloud_project / google_cloud_region — Vertex AI and Firestore target
#   - firestore_ai_database — separate DB from server ("harehare-ai")
#   - vertex_embedding_model — text-multilingual-embedding-002 (768-dim)
#   - vertex_llm_model — gemini-2.5-flash
#   - max_retrieval_docs=20, rerank_top_k=5 — retrieval pipeline tunables
#   - chunk_size=512, chunk_overlap=64 — ingestion chunking tunables
#   - enforce_api_keys — when True, APIKeyMiddleware validates X-API-Key header
#
# get_settings() is @lru_cached — single instance for the process lifetime.

"""Application configuration via Pydantic BaseSettings."""
from functools import lru_cache
from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_APP_VERSION = "1.0.2"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    google_cloud_project: str = "harehare-d441a"
    google_cloud_region: str = "asia-south1"
    firestore_ai_database: str = Field(
        default="harehare-ai",
        validation_alias=AliasChoices("FIRESTORE_AI_DATABASE", "FIRESTORE_DATABASE"),
    )
    vertex_embedding_model: str = "text-multilingual-embedding-002"
    vertex_llm_model: str = "gemini-2.5-flash"
    gcs_deity_media_bucket: str = Field(
        default="",
        validation_alias=AliasChoices("GCS_DEITY_MEDIA_BUCKET"),
    )
    api_key_header: str = "X-API-Key"
    enforce_api_keys: bool = False
    log_level: str = "INFO"
    max_retrieval_docs: int = 20
    rerank_top_k: int = 5
    chunk_size: int = 512
    chunk_overlap: int = 64
    max_history_turns: int = 10
    app_version: str = Field(
        default=DEFAULT_APP_VERSION,
        validation_alias=AliasChoices("APP_VERSION"),
    )

    @field_validator("app_version", mode="before")
    @classmethod
    def _coerce_blank_app_version(cls, value: object) -> str:
        """Coerce missing/blank APP_VERSION to a safe default.

        Cloud Run env vars can be set to an empty string if a shell variable was
        unset during deploy (e.g., APP_VERSION=${VERSION} when VERSION="").
        FastAPI asserts version is truthy, so we must never return "".
        """
        if value is None:
            return DEFAULT_APP_VERSION
        if isinstance(value, str) and not value.strip():
            return DEFAULT_APP_VERSION
        return str(value)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings singleton."""
    return Settings()
