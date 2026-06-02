from __future__ import annotations

import os
from functools import lru_cache
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- LLM ---
    openai_api_key: str = Field(..., description="OpenAI API key")
    openai_model: str = Field("gpt-4o", description="Primary reasoning model")
    openai_model_fast: str = Field("gpt-4o-mini", description="Fast model for lightweight tasks")
    openai_embedding_model: str = Field("text-embedding-3-large")
    openai_embedding_dimensions: int = Field(3072)

    # --- Qdrant ---
    qdrant_url: str = Field("http://localhost:6333")
    qdrant_api_key: Optional[str] = Field(None)
    qdrant_collection: str = Field("kosovo_laws")
    qdrant_sparse_model: str = Field("prithivida/Splade_PP_en_v1")

    # --- LangSmith ---
    langchain_tracing_v2: bool = Field(False)
    langchain_api_key: Optional[str] = Field(None)
    langchain_project: str = Field("legal-ai-kosovo")
    langchain_endpoint: str = Field("https://api.smith.langchain.com")

    # --- Kosovo Gazette Scraper ---
    gazette_base_url: str = Field("https://gzk.rks-gov.net/")
    gazette_laws_path: str = Field("/LegalDocumentList.aspx")
    scraper_concurrency: int = Field(3, ge=1, le=10)
    scraper_request_delay_ms: int = Field(1500, ge=500)

    # --- Pipeline ---
    max_critic_retries: int = Field(3, ge=1, le=5)
    ingestion_batch_size: int = Field(10, ge=1)
    min_relevance_score: float = Field(0.40, ge=0.0, le=1.0)
    retrieval_top_k: int = Field(8, ge=3, le=20)

    # --- API ---
    api_host: str = Field("0.0.0.0")
    api_port: int = Field(8000)
    api_debug: bool = Field(False)
    cors_origins: str = Field(
        "*",
        description="Comma-separated allowed CORS origins. Use '*' for local dev, real domains in prod.",
    )

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    # --- Database ---
    tracker_db_url: str = Field("sqlite+aiosqlite:///./data/ingestion_tracker.db")

    # --- Security ---
    api_keys_raw: str = Field(
        "",
        alias="LEGAL_AI_API_KEYS",
        description="Comma-separated list of valid X-API-Key values. Empty = auth disabled (dev only).",
    )

    # --- Re-ranking ---
    cohere_api_key: Optional[str] = Field(None, description="Cohere API key for multilingual reranking. Optional but recommended.")

    # --- Distributed state ---
    redis_url: Optional[str] = Field(None, description="Redis URL for distributed sync registry. e.g. redis://localhost:6379/0")

    # --- Scheduler ---
    ingestion_cron_hour: int = Field(2, ge=0, le=23)
    ingestion_cron_minute: int = Field(0, ge=0, le=59)

    @field_validator("openai_api_key")
    @classmethod
    def validate_api_key(cls, v: str) -> str:
        if not v or v == "sk-...":
            raise ValueError("A valid OPENAI_API_KEY must be set in environment")
        return v

    @property
    def api_keys(self) -> set[str]:
        """Parsed set of valid API keys from the comma-separated config string."""
        return {k.strip() for k in self.api_keys_raw.split(",") if k.strip()}

    @property
    def gazette_laws_url(self) -> str:
        return self.gazette_base_url.rstrip("/") + self.gazette_laws_path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
