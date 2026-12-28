"""FastAPI dependencies for API key auth, DB session, and job enqueueing."""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Callable

from fastapi import Depends, Header, HTTPException, status

from app.config import Settings, get_settings
from app.worker.queue import enqueue_document_job

EnqueueFn = Callable[[uuid.UUID, uuid.UUID, Settings], str]


def require_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    settings: Settings = Depends(get_settings),
) -> str:
    """Enforce constant-time X-API-Key authentication on all protected endpoints."""
    expected = settings.api_key
    if not expected or not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "UNAUTHORIZED",
                "message": "Missing or invalid X-API-Key header.",
            },
        )
    return x_api_key


def get_enqueue_fn() -> EnqueueFn:
    """Provide RQ enqueue callable (overridable in automated tests)."""
    return enqueue_document_job
