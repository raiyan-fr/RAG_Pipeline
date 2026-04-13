"""Application configuration via Pydantic BaseSettings."""
from functools import lru_cache
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    api_key_header: str = "X-API-Key"
    enforce_api_keys: bool = False
    log_level: str = "INFO"
    max_retrieval_docs: int = 20
    rerank_top_k: int = 5
    chunk_size: int = 512
    chunk_overlap: int = 64
    max_history_turns: int = 10
    app_version: str = "1.0.2"


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings singleton."""
    return Settings()
