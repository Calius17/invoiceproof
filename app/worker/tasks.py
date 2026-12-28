"""Background RQ task that parses a digital PDF and runs Gemini structured extraction."""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_session_factory
from app.extraction.client import (
    ExtractionClientError,
    GenAIClient,
    GoogleGenAIClient,
    TransientExtractionError,
)
from app.extraction.extractor import (
    extract_document,
    normalize_invoice_number,
    normalize_supplier_name,
)
from app.models import FileUnit, ProcessingJob, Record, RecordLineItem, SourceFile
from app.parsing.pdf import PDFParseError, extract_digital_pdf

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def process_document(
    source_file_id: uuid.UUID,
    job_id: uuid.UUID,
    *,
    session: Session,
    settings: Settings,
    genai_client: GenAIClient | None = None,
) -> SourceFile:
    """Execute digital PDF extraction -> Gemini structured extraction -> DB persistence."""
    started = time.monotonic()

    source_file = session.get(SourceFile, source_file_id)
    if source_file is None:
        raise ValueError(f"SourceFile {source_file_id} not found.")

    job = session.get(ProcessingJob, job_id)
    if job is None:
        job = ProcessingJob(
            id=job_id,
            source_file_id=source_file.id,
            attempt=1,
            trigger="worker",
            state="running",
            stage="parse",
            started_at=_utcnow(),
        )
        session.add(job)
    else:
        job.state = "running"
        job.stage = "parse"
        job.started_at = _utcnow()
        job.error_message = None

    source_file.status = "parsing"
    source_file.error_code = None
    source_file.error_message = None
    session.commit()

    # Stage 1: Parse digital PDF with pdfplumber in bounded windows
    parse_start = time.monotonic()
    try:
        parsed_pdf = extract_digital_pdf(
            Path(source_file.stored_path),
            window_pages=settings.pdf_parse_window_pages,
            max_pages=settings.max_pages_per_file,
        )
    except PDFParseError as exc:
        logger.warning("Deterministic PDF parse failure for %s: %s", source_file.id, exc.message)
        source_file.status = "failed"
        source_file.error_code = exc.code
        source_file.error_message = exc.message
        job.state = "failed"
        job.error_message = exc.message
        job.finished_at = _utcnow()
        session.commit()
        return source_file

    parse_ms = int((time.monotonic() - parse_start) * 1000)

    # Checkpoint FileUnits idempotently
    existing_indices = set(
        session.scalars(
            select(FileUnit.unit_index).where(FileUnit.source_file_id == source_file.id)
        ).all()
    )
    for page in parsed_pdf.pages:
        if page.page_number in existing_indices:
            continue
        session.add(
            FileUnit(
                source_file_id=source_file.id,
                unit_index=page.page_number,
                unit_label=f"page:{page.page_number}",
                extraction_method=page.extraction_method,
                raw_text=page.text,
                meta_json={"char_count": len(page.text)},
            )
        )

    source_file.total_units = parsed_pdf.total_pages
    source_file.processed_units = parsed_pdf.total_pages
    source_file.status = "extracting"
    job.stage = "extract"
    session.commit()

    # Stage 2: Extract structured data with Gemini using app/prompts/extraction.md
    extract_start = time.monotonic()
    client = genai_client or GoogleGenAIClient(settings)
    prompt_path = Path(settings.extraction_prompt_path)

    try:
        extracted = extract_document(
            parsed_pdf.combined_text,
            client=client,
            prompt_path=prompt_path,
        )
    except TransientExtractionError as exc:
        logger.error("Transient Gemini failure for %s: %s", source_file.id, exc)
        source_file.status = "failed"
        source_file.error_code = "EXTRACTION_TRANSIENT_ERROR"
        source_file.error_message = str(exc)
        job.state = "failed"
        job.error_message = str(exc)
        job.finished_at = _utcnow()
        session.commit()
        raise
    except ExtractionClientError as exc:
        logger.error("Non-retryable extraction failure for %s: %s", source_file.id, exc)
        source_file.status = "failed"
        source_file.error_code = "EXTRACTION_FAILED"
        source_file.error_message = str(exc)
        job.state = "failed"
        job.error_message = str(exc)
        job.finished_at = _utcnow()
        session.commit()
        return source_file

    extract_ms = int((time.monotonic() - extract_start) * 1000)

    # Stage 3: Persist Record + RecordLineItems idempotently (segment_index=0)
    record = session.scalar(
        select(Record).where(
            Record.source_file_id == source_file.id,
            Record.segment_index == 0,
        )
    )
    if record is None:
        record = Record(
            source_file_id=source_file.id,
            segment_index=0,
            source_kind=source_file.source_kind,
            raw_text=parsed_pdf.combined_text,
        )
        session.add(record)

    record.page_start = 1
    record.page_end = parsed_pdf.total_pages
    record.document_type = extracted.document_type
    record.extraction_mode = "gemini_text"
    record.extraction_status = "extracted"
    record.validation_status = "valid"
    record.needs_review = bool(extracted.uncertain_fields)
    record.invoice_number = extracted.invoice_number
    record.norm_invoice_number = normalize_invoice_number(extracted.invoice_number)
    record.invoice_date = extracted.invoice_date
    record.invoice_date_raw = extracted.invoice_date_raw
    record.supplier_name = extracted.supplier_name
    record.norm_supplier_name = normalize_supplier_name(extracted.supplier_name)
    record.customer_name = extracted.customer_name
    record.currency = extracted.currency
    record.subtotal = extracted.subtotal
    record.tax = extracted.tax
    record.discount = extracted.discount
    record.shipping = extracted.shipping
    record.total = extracted.total
    record.uncertain_fields = extracted.uncertain_fields
    record.evidence_json = extracted.evidence
    record.raw_text = parsed_pdf.combined_text
    session.flush()

    session.execute(delete(RecordLineItem).where(RecordLineItem.record_id == record.id))
    for idx, item in enumerate(extracted.line_items):
        session.add(
            RecordLineItem(
                record_id=record.id,
                line_index=idx,
                description=item.description,
                quantity=item.quantity,
                unit_price=item.unit_price,
                amount=item.amount,
            )
        )

    total_ms = int((time.monotonic() - started) * 1000)
    source_file.status = "completed"
    source_file.error_code = None
    source_file.error_message = None

    job.state = "succeeded"
    job.stage = "done"
    job.metrics_json = {
        "digital_pages": parsed_pdf.total_pages,
        "llm_calls": 1,
        "parse_ms": parse_ms,
        "extract_ms": extract_ms,
        "total_ms": total_ms,
    }
    job.finished_at = _utcnow()
    session.commit()

    logger.info(
        "Completed document %s (%s) in %dms (pages=%d)",
        source_file.id,
        source_file.original_filename,
        total_ms,
        parsed_pdf.total_pages,
    )
    return source_file


def process_document_job(source_file_id: str, job_id: str) -> None:
    """RQ worker entry point for processing a queued document."""
    settings = get_settings()
    session_factory = get_session_factory()
    session = session_factory()
    try:
        process_document(
            uuid.UUID(source_file_id),
            uuid.UUID(job_id),
            session=session,
            settings=settings,
        )
    finally:
        session.close()
