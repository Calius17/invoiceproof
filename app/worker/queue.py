"""Redis + RQ queue helpers."""

from __future__ import annotations

import uuid

from redis import Redis
from rq import Queue, Retry

from app.config import Settings, get_settings


def get_redis_connection(settings: Settings | None = None) -> Redis:
    cfg = settings or get_settings()
    return Redis.from_url(cfg.redis_url)


def get_queue(settings: Settings | None = None) -> Queue:
    cfg = settings or get_settings()
    return Queue(name=cfg.rq_queue_name, connection=get_redis_connection(cfg))


def enqueue_document_job(
    source_file_id: uuid.UUID,
    job_id: uuid.UUID,
    settings: Settings | None = None,
    *,
    mode: str = "failed_only",
    overwrite_manual: bool = False,
) -> str:
    """Enqueue background document processing job on RQ with retry backoff."""
    cfg = settings or get_settings()
    queue = get_queue(cfg)
    rq_job = queue.enqueue(
        "app.worker.tasks.process_document_job",
        str(source_file_id),
        str(job_id),
        mode,
        overwrite_manual,
        job_timeout=cfg.rq_job_timeout_seconds,
        retry=Retry(max=2, interval=[15, 60]),
    )
    return rq_job.id
