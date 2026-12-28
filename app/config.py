"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed environment settings for API, worker, parsing, and Gemini."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    api_key: str = Field(default="dev-local-api-key", alias="API_KEY")

    database_url: str = Field(
        default="postgresql+psycopg://invoiceproof:invoiceproof@postgres:5432/invoiceproof",
        alias="DATABASE_URL",
    )
    redis_url: str = Field(default="redis://redis:6379/0", alias="REDIS_URL")
    rq_queue_name: str = Field(default="invoiceproof", alias="RQ_QUEUE_NAME")
    rq_job_timeout_seconds: int = Field(default=1800, alias="RQ_JOB_TIMEOUT_SECONDS")

    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-3.5-flash-lite", alias="GEMINI_MODEL")
    gemini_embedding_model: str = Field(
        default="gemini-embedding-001",
        alias="GEMINI_EMBEDDING_MODEL",
    )
    gemini_timeout_seconds: int = Field(default=60, ge=1, alias="GEMINI_TIMEOUT_SECONDS")
    gemini_max_retries: int = Field(default=4, ge=0, alias="GEMINI_MAX_RETRIES")
    gemini_request_delay_seconds: float = Field(
        default=0.5,
        ge=0.0,
        alias="GEMINI_REQUEST_DELAY_SECONDS",
    )
    gemini_backoff_base_seconds: float = Field(
        default=2.0,
        ge=0.1,
        alias="GEMINI_BACKOFF_BASE_SECONDS",
    )
    gemini_backoff_max_seconds: float = Field(
        default=60.0,
        ge=1.0,
        alias="GEMINI_BACKOFF_MAX_SECONDS",
    )

    upload_dir: str = Field(default="/data/uploads", alias="UPLOAD_DIR")
    max_upload_mb: int = Field(default=100, ge=1, alias="MAX_UPLOAD_MB")
    max_pages_per_file: int = Field(default=1200, ge=1, alias="MAX_PAGES_PER_FILE")
    pdf_parse_window_pages: int = Field(default=25, ge=1, alias="PDF_PARSE_WINDOW_PAGES")

    extraction_prompt_path: str = Field(
        default="app/prompts/extraction.md",
        alias="EXTRACTION_PROMPT_PATH",
    )
    cors_origins: str = Field(
        default="http://localhost:3000,http://localhost:5173",
        alias="CORS_ORIGINS",
    )

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def upload_path(self) -> Path:
        return Path(self.upload_dir)


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
