"""Shared pytest fixtures for offline testing (never calls real Gemini API)."""

from __future__ import annotations

import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_enqueue_fn, get_genai_client
from app.config import Settings, get_settings
from app.db import Base, get_db
from app.extraction.client import FakeGenAIClient
from app.main import create_app

TEST_API_KEY = "test-secret-api-key"


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    return Settings(
        API_KEY=TEST_API_KEY,
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://localhost:6379/0",
        GEMINI_API_KEY="",
        GEMINI_MODEL="gemini-2.5-flash",
        UPLOAD_DIR=str(tmp_path / "uploads"),
        EXTRACTION_PROMPT_PATH="app/prompts/extraction.md",
        GEMINI_REQUEST_DELAY_SECONDS=0.0,
    )


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture()
def enqueued_jobs() -> list[tuple[uuid.UUID, uuid.UUID]]:
    return []


@pytest.fixture()
def fake_genai_client() -> FakeGenAIClient:
    return FakeGenAIClient()


@pytest.fixture()
def api_client(
    db_session: Session,
    test_settings: Settings,
    enqueued_jobs: list[tuple[uuid.UUID, uuid.UUID]],
    fake_genai_client: FakeGenAIClient,
) -> Generator[TestClient, None, None]:
    app = create_app()

    def override_db() -> Generator[Session, None, None]:
        yield db_session

    def override_settings() -> Settings:
        return test_settings

    def fake_enqueue(
        source_file_id: uuid.UUID,
        job_id: uuid.UUID,
        _settings: Settings,
        *,
        mode: str = "failed_only",
        overwrite_manual: bool = False,
    ) -> str:
        enqueued_jobs.append((source_file_id, job_id))
        return f"fake-rq-{job_id}"

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = override_settings
    app.dependency_overrides[get_enqueue_fn] = lambda: fake_enqueue
    app.dependency_overrides[get_genai_client] = lambda: fake_genai_client

    with TestClient(app) as client:
        yield client
