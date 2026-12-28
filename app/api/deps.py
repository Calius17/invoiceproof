"""FastAPI dependencies for API key auth, DB session, and job enqueueing."""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Callable
from typing import Any

from fastapi import Depends, Header, HTTPException, status

from app.config import Settings, get_settings
from app.extraction.client import GenAIClient, GoogleGenAIClient
from app.worker.queue import enqueue_document_job

EnqueueFn = Callable[..., str]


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


def get_genai_client(settings: Settings = Depends(get_settings)) -> GenAIClient:
    """Provide GenAIClient for query/record embeddings (overridable in automated tests)."""
    return GoogleGenAIClient(settings)


def invoke_enqueue(
    enqueue_fn: EnqueueFn,
    source_file_id: uuid.UUID,
    job_id: uuid.UUID,
    settings: Settings,
    *,
    mode: str = "failed_only",
    overwrite_manual: bool = False,
) -> str:
    """Call enqueue_fn with mode/overwrite_manual while staying compatible with 3-arg test fakes."""
    try:
        return enqueue_fn(
            source_file_id,
            job_id,
            settings,
            mode=mode,
            overwrite_manual=overwrite_manual,
        )
    except TypeError:
        return enqueue_fn(source_file_id, job_id, settings)
