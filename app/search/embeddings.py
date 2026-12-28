"""768-dimension record text canonicalization, batched embedding generation, and backfill."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import Settings
from app.extraction.client import GenAIClient
from app.models import Record
from app.schemas import format_money

logger = logging.getLogger(__name__)

MAX_RAW_TEXT_CHARS = 2500


def build_record_embedding_text(record: Record) -> str:
    """Build a canonical, compact text representation of a Record for semantic embedding."""
    parts: list[str] = [f"Document type: {record.document_type}"]
    if record.supplier_name:
        parts.append(f"Supplier: {record.supplier_name}")
    if record.customer_name:
        parts.append(f"Customer: {record.customer_name}")
    if record.invoice_number:
        parts.append(f"Invoice number: {record.invoice_number}")
    if record.invoice_date:
        parts.append(f"Date: {record.invoice_date.isoformat()}")
    elif record.invoice_date_raw:
        parts.append(f"Date: {record.invoice_date_raw}")
    if record.currency:
        parts.append(f"Currency: {record.currency.strip()}")
    if record.subtotal is not None:
        parts.append(f"Subtotal: {format_money(record.subtotal)}")
    if record.tax is not None:
        parts.append(f"Tax: {format_money(record.tax)}")
    if record.total is not None:
        parts.append(f"Total: {format_money(record.total)}")
    if record.sheet_name:
        parts.append(f"Sheet: {record.sheet_name}")

    line_descs: list[str] = []
    for item in record.line_items:
        if item.description:
            amt = format_money(item.amount)
            line_descs.append(f"{item.description} ({amt})" if amt else item.description)
    if line_descs:
        parts.append("Line items: " + "; ".join(line_descs[:40]))

    raw = (record.raw_text or "").strip()
    if raw:
        parts.append("Text: " + raw[:MAX_RAW_TEXT_CHARS])

    return "\n".join(parts)


def embed_records(
    session: Session,
    records: Sequence[Record],
    client: GenAIClient,
    *,
    batch_size: int = 50,
    output_dimensionality: int = 768,
) -> int:
    """Generate and attach 768-dim embeddings to the given records in batches.

    Returns the number of records updated with embeddings.
    """
    if not records:
        return 0

    updated = 0
    step = max(1, batch_size)
    for start in range(0, len(records), step):
        batch = list(records[start : start + step])
        texts = [build_record_embedding_text(rec) for rec in batch]
        vectors = client.embed_texts(
            texts,
            task_type="RETRIEVAL_DOCUMENT",
            output_dimensionality=output_dimensionality,
        )
        for rec, vec in zip(batch, vectors, strict=True):
            rec.embedding = vec
            updated += 1
        session.flush()
    return updated


def embed_source_file_records(
    session: Session,
    source_file_id: uuid.UUID,
    client: GenAIClient,
    settings: Settings,
) -> int:
    """Generate embeddings for all extracted records belonging to a SourceFile."""
    records = session.scalars(
        select(Record)
        .where(
            Record.source_file_id == source_file_id,
            Record.extraction_status == "extracted",
        )
        .options(selectinload(Record.line_items))
        .order_by(Record.segment_index.asc())
    ).all()
    return embed_records(
        session,
        records,
        client,
        batch_size=settings.embedding_batch_size,
        output_dimensionality=settings.embedding_dimensions,
    )


def backfill_missing_embeddings(
    session: Session,
    client: GenAIClient,
    settings: Settings,
    *,
    force: bool = False,
) -> int:
    """Backfill 768-dim embeddings for existing extracted records missing an embedding."""
    stmt = (
        select(Record)
        .where(Record.extraction_status == "extracted")
        .options(selectinload(Record.line_items))
        .order_by(Record.created_at.asc())
    )
    if not force:
        stmt = stmt.where(Record.embedding.is_(None))
    records = session.scalars(stmt).all()
    if not records:
        return 0
    count = embed_records(
        session,
        records,
        client,
        batch_size=settings.embedding_batch_size,
        output_dimensionality=settings.embedding_dimensions,
    )
    session.commit()
    logger.info("Backfilled %d record embedding(s).", count)
    return count
