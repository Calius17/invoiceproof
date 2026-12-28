"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed environment settings for API, worker, parsing, and Gemini."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    api_key: str = Field(default="", alias="API_KEY", validate_default=True)

    @field_validator("api_key", mode="before")
    @classmethod
    def _validate_api_key(cls, value: object) -> str:
        if value is None:
            raise ValueError(
                "API_KEY is not set. Set a non-empty API_KEY in .env or the environment."
            )
        cleaned = str(value).strip()
        if not cleaned:
            raise ValueError(
                "API_KEY is not set. Set a non-empty API_KEY in .env or the environment."
            )
        return cleaned

    database_url: str = Field(
        default="postgresql+psycopg://invoiceproof:invoiceproof@postgres:5432/invoiceproof",
        alias="DATABASE_URL",
    )
    redis_url: str = Field(default="redis://redis:6379/0", alias="REDIS_URL")
    rq_queue_name: str = Field(default="invoiceproof", alias="RQ_QUEUE_NAME")
    rq_job_timeout_seconds: int = Field(default=7200, alias="RQ_JOB_TIMEOUT_SECONDS")

    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-3.5-flash-lite", alias="GEMINI_MODEL")
    gemini_vision_model: str = Field(default="", alias="GEMINI_VISION_MODEL")
    gemini_embedding_model: str = Field(
        default="gemini-embedding-001",
        alias="GEMINI_EMBEDDING_MODEL",
    )
    embedding_dimensions: int = Field(default=768, ge=1, le=3072, alias="EMBEDDING_DIMENSIONS")
    embedding_batch_size: int = Field(default=50, ge=1, le=100, alias="EMBEDDING_BATCH_SIZE")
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
    max_files_per_upload: int = Field(default=50, ge=1, alias="MAX_FILES_PER_UPLOAD")
    max_pages_per_file: int = Field(default=1200, ge=1, alias="MAX_PAGES_PER_FILE")
    max_pages_per_invoice: int = Field(default=15, ge=1, alias="MAX_PAGES_PER_INVOICE")
    max_archive_uncompressed_mb: int = Field(
        default=200,
        ge=1,
        alias="MAX_ARCHIVE_UNCOMPRESSED_MB",
    )
    max_archive_expansion_ratio: float = Field(
        default=100.0,
        ge=1.0,
        alias="MAX_ARCHIVE_EXPANSION_RATIO",
    )
    max_archive_entries: int = Field(default=2000, ge=1, alias="MAX_ARCHIVE_ENTRIES")
    max_spreadsheet_rows: int = Field(default=50000, ge=1, alias="MAX_SPREADSHEET_ROWS")
    pdf_parse_window_pages: int = Field(default=25, ge=1, alias="PDF_PARSE_WINDOW_PAGES")
    ocr_min_digital_chars: int = Field(default=40, ge=0, alias="OCR_MIN_DIGITAL_CHARS")
    ocr_render_dpi: int = Field(default=200, ge=72, le=400, alias="OCR_RENDER_DPI")
    ocr_vision_fallback_threshold: float = Field(
        default=70.0,
        ge=0.0,
        le=100.0,
        alias="OCR_VISION_FALLBACK_THRESHOLD",
    )
    ocr_numeric_confidence_threshold: float = Field(
        default=80.0,
        ge=0.0,
        le=100.0,
        alias="OCR_NUMERIC_CONFIDENCE_THRESHOLD",
    )
    vision_max_pages_per_job: int = Field(default=25, ge=0, alias="VISION_MAX_PAGES_PER_JOB")
    vision_max_pages_per_invoice: int = Field(
        default=3,
        ge=1,
        alias="VISION_MAX_PAGES_PER_INVOICE",
    )

    extraction_prompt_path: str = Field(
        default="app/prompts/extraction.md",
        alias="EXTRACTION_PROMPT_PATH",
    )
    cors_origins: str = Field(
        default="http://localhost:3000,http://localhost:5173",
        alias="CORS_ORIGINS",
    )

    @property
    def effective_vision_model(self) -> str:
        return self.gemini_vision_model.strip() or self.gemini_model

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def max_archive_uncompressed_bytes(self) -> int:
        return self.max_archive_uncompressed_mb * 1024 * 1024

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
