"""Unauthenticated health and readiness endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from rq import Worker
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_db
from app.schemas import HealthResponse
from app.worker.queue import get_redis_connection

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health_check(
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HealthResponse:
    """Verify PostgreSQL (with pgvector) and Redis connectivity without requiring an API key."""
    db_status = "ok"
    pgvector_ready = False
    try:
        db.execute(text("SELECT 1"))
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            ext = db.execute(
                text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
            ).scalar_one_or_none()
            pgvector_ready = ext is not None
        else:
            pgvector_ready = True
    except Exception:
        db_status = "error"

    redis_status = "ok"
    worker_count = 0
    try:
        conn = get_redis_connection(settings)
        conn.ping()
        worker_count = len(Worker.all(connection=conn))
    except Exception:
        redis_status = "error"

    overall = "ok" if (db_status == "ok" and redis_status == "ok" and pgvector_ready) else "degraded"
    if overall != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status=overall,
        database=db_status,
        pgvector=pgvector_ready,
        redis=redis_status,
        workers=worker_count,
    )
