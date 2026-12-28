"""Background RQ task: parse, split, extract (with capped vision fallback), validate, and cross-check."""

from __future__ import annotations

import logging
import time
import uuid
from datetime import date, datetime, timezone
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
from app.models import (
    FileUnit,
    ProcessingJob,
    Record,
    RecordLineItem,
    SourceFile,
    ValidationIssue,
)
from app.parsing.ocr import (
    ImageParseError,
    ParsedImagePage,
    extract_image_file,
    render_image_frame_png,
)
from app.parsing.pdf import (
    PDFParseError,
    ParsedPage,
    extract_pdf_pages,
    render_pdf_page_png,
)
from app.parsing.splitter import DocumentSegment, PageInput, split_pages_into_segments
from app.parsing.spreadsheet import (
    ParsedSheetUnit,
    SpreadsheetParseError,
    extract_spreadsheet,
)
from app.schemas import ExtractedDocument
from app.search.embeddings import embed_source_file_records
from app.validation.rules import get_missing_required_fields
from app.validation.service import log_processing_event, validate_and_crosscheck_source_file
from app.validation.types import ValidationFinding

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _upsert_file_unit(
    session: Session,
    source_file_id: uuid.UUID,
    existing_indices: set[int],
    *,
    unit_index: int,
    unit_label: str,
    extraction_method: str,
    ocr_confidence,
    raw_text: str,
    meta_json: dict,
) -> None:
    if unit_index in existing_indices:
        return
    session.add(
        FileUnit(
            source_file_id=source_file_id,
            unit_index=unit_index,
            unit_label=unit_label,
            extraction_method=extraction_method,
            ocr_confidence=ocr_confidence,
            raw_text=raw_text,
            meta_json=meta_json,
        )
    )
    existing_indices.add(unit_index)


def _persist_extracted_record(
    session: Session,
    source_file: SourceFile,
    *,
    segment_index: int,
    extracted: ExtractedDocument,
    extraction_mode: str,
    raw_text: str,
    page_start: int | None = None,
    page_end: int | None = None,
    sheet_name: str | None = None,
    row_number: int | None = None,
) -> Record:
    record = session.scalar(
        select(Record).where(
            Record.source_file_id == source_file.id,
            Record.segment_index == segment_index,
        )
    )
    if record is None:
        record = Record(
            source_file_id=source_file.id,
            segment_index=segment_index,
            source_kind=source_file.source_kind,
            raw_text=raw_text,
        )
        session.add(record)

    record.page_start = page_start
    record.page_end = page_end
    record.sheet_name = sheet_name
    record.row_number = row_number
    record.document_type = extracted.document_type
    record.extraction_mode = extraction_mode
    record.extraction_status = "extracted"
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
    record.raw_text = raw_text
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
    session.flush()
    return record


def _persist_failed_record(
    session: Session,
    source_file: SourceFile,
    *,
    segment_index: int,
    raw_text: str,
    code: str,
    message: str,
    page_start: int | None = None,
    page_end: int | None = None,
    sheet_name: str | None = None,
    row_number: int | None = None,
) -> Record:
    record = session.scalar(
        select(Record).where(
            Record.source_file_id == source_file.id,
            Record.segment_index == segment_index,
        )
    )
    if record is None:
        record = Record(
            source_file_id=source_file.id,
            segment_index=segment_index,
            source_kind=source_file.source_kind,
            raw_text=raw_text,
        )
        session.add(record)

    record.page_start = page_start
    record.page_end = page_end
    record.sheet_name = sheet_name
    record.row_number = row_number
    record.extraction_status = "failed"
    record.validation_status = "needs_review"
    record.needs_review = True
    record.raw_text = raw_text
    session.flush()

    session.execute(delete(ValidationIssue).where(ValidationIssue.record_id == record.id))
    session.add(
        ValidationIssue(
            record_id=record.id,
            code=code,
            severity="error",
            message=message,
        )
    )
    return record


def _fail_file_and_job(
    session: Session,
    source_file: SourceFile,
    job: ProcessingJob,
    *,
    code: str,
    message: str,
    stage: str | None = None,
) -> SourceFile:
    source_file.status = "failed"
    source_file.error_code = code
    source_file.error_message = message
    job.state = "failed"
    job.error_message = message
    job.finished_at = _utcnow()
    log_processing_event(
        session,
        source_file_id=source_file.id,
        job_id=job.id,
        event_type="job_failed",
        level="error",
        stage=stage or job.stage,
        message=f"Processing failed ({code}): {message}",
        details={"code": code},
    )
    session.commit()
    return source_file


def _render_pages_for_vision(
    stored_path: Path,
    source_kind: str,
    page_numbers: list[int],
    dpi: int,
) -> list[tuple[bytes, str]]:
    images: list[tuple[bytes, str]] = []
    for pnum in page_numbers:
        if source_kind == "pdf":
            png_bytes = render_pdf_page_png(stored_path, pnum, dpi=dpi)
        else:
            png_bytes = render_image_frame_png(stored_path, pnum)
        images.append((png_bytes, "image/png"))
    return images


def _should_skip_existing_record(
    existing_rec: Record | None,
    *,
    mode: str,
    overwrite_manual: bool,
) -> bool:
    if existing_rec is None:
        return False
    if mode == "failed_only" and existing_rec.extraction_status == "extracted":
        return True
    if mode == "full" and existing_rec.is_manually_corrected and not overwrite_manual:
        return True
    return False


def _run_embedding_stage(
    session: Session,
    source_file: SourceFile,
    job: ProcessingJob,
    client: GenAIClient,
    settings: Settings,
) -> tuple[int, int]:
    """Generate 768-dim embeddings for extracted records of source_file."""
    job.stage = "embed"
    session.commit()
    embed_start = time.monotonic()
    try:
        embedded = embed_source_file_records(session, source_file.id, client, settings)
        embed_ms = int((time.monotonic() - embed_start) * 1000)
        log_processing_event(
            session,
            source_file_id=source_file.id,
            job_id=job.id,
            event_type="embeddings_created",
            level="info",
            stage="embed",
            message=(
                f"Generated {settings.embedding_dimensions}-dim embeddings for "
                f"{embedded} record(s) in {embed_ms}ms."
            ),
            details={
                "embedded_records": embedded,
                "dimensions": settings.embedding_dimensions,
                "embed_ms": embed_ms,
            },
        )
        session.commit()
        return embedded, embed_ms
    except Exception as exc:
        embed_ms = int((time.monotonic() - embed_start) * 1000)
        logger.warning("Embedding generation failed for %s: %s", source_file.id, exc)
        log_processing_event(
            session,
            source_file_id=source_file.id,
            job_id=job.id,
            event_type="embeddings_failed",
            level="warning",
            stage="embed",
            message=f"Embedding generation failed: {exc}",
            details={"embed_ms": embed_ms},
        )
        session.commit()
        return 0, embed_ms


def process_document(
    source_file_id: uuid.UUID,
    job_id: uuid.UUID,
    *,
    session: Session,
    settings: Settings,
    genai_client: GenAIClient | None = None,
    today: date | None = None,
    mode: str = "failed_only",
    overwrite_manual: bool = False,
) -> SourceFile:
    """Execute parse -> split -> extract (with capped vision fallback) -> validate -> cross-check."""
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
        session.flush()
    else:
        job.state = "running"
        job.stage = "parse"
        job.started_at = _utcnow()
        job.error_message = None

    source_file.status = "parsing"
    source_file.error_code = None
    source_file.error_message = None
    log_processing_event(
        session,
        source_file_id=source_file.id,
        job_id=job.id,
        event_type="job_started",
        level="info",
        stage="parse",
        message=f"Started processing '{source_file.original_filename}' ({source_file.source_kind}).",
        details={"file_ext": source_file.file_ext, "size_bytes": source_file.size_bytes},
    )
    session.commit()

    stored_path = Path(source_file.stored_path)
    existing_unit_indices = set(
        session.scalars(
            select(FileUnit.unit_index).where(FileUnit.source_file_id == source_file.id)
        ).all()
    )

    parse_start = time.monotonic()
    digital_pages = 0
    ocr_pages = 0
    vision_pages_used = 0
    llm_calls = 0
    succeeded_segments = 0
    failed_segments = 0
    extra_issues_by_record: dict[uuid.UUID, list[ValidationFinding]] = {}
    bad_numeric_by_record: dict[uuid.UUID, dict[str, str]] = {}

    # -----------------------------------------------------------------------
    # Branch A: Spreadsheets (XLSX, XLS, CSV)
    # -----------------------------------------------------------------------
    if source_file.source_kind == "spreadsheet":
        def on_sheet_parsed(unit: ParsedSheetUnit, total_sheets: int) -> None:
            _upsert_file_unit(
                session,
                source_file.id,
                existing_unit_indices,
                unit_index=unit.unit_index,
                unit_label=f"sheet:{unit.sheet_name}"[:128],
                extraction_method="spreadsheet",
                ocr_confidence=None,
                raw_text=unit.raw_text,
                meta_json=unit.meta,
            )
            source_file.total_units = total_sheets
            source_file.processed_units = unit.unit_index
            session.commit()

        try:
            parsed_sheet_doc = extract_spreadsheet(
                stored_path,
                source_file.file_ext,
                max_rows=settings.max_spreadsheet_rows,
                on_sheet_parsed=on_sheet_parsed,
            )
        except SpreadsheetParseError as exc:
            logger.warning("Spreadsheet parse failure for %s: %s", source_file.id, exc.message)
            return _fail_file_and_job(
                session,
                source_file,
                job,
                code=exc.code,
                message=exc.message,
                stage="parse",
            )

        parse_ms = int((time.monotonic() - parse_start) * 1000)
        log_processing_event(
            session,
            source_file_id=source_file.id,
            job_id=job.id,
            event_type="parse_completed",
            level="info",
            stage="parse",
            message=(
                f"Parsed {parsed_sheet_doc.total_sheets} sheet(s) yielding "
                f"{len(parsed_sheet_doc.records)} record(s)."
            ),
            details={
                "sheets": parsed_sheet_doc.total_sheets,
                "records": len(parsed_sheet_doc.records),
                "parse_ms": parse_ms,
            },
        )
        source_file.status = "extracting"
        job.stage = "extract"
        session.commit()

        extract_start = time.monotonic()
        client = genai_client or GoogleGenAIClient(settings)
        prompt_path = Path(settings.extraction_prompt_path)

        for seg_idx, sp_rec in enumerate(parsed_sheet_doc.records):
            existing_rec = session.scalar(
                select(Record).where(
                    Record.source_file_id == source_file.id,
                    Record.segment_index == seg_idx,
                )
            )
            if _should_skip_existing_record(
                existing_rec, mode=mode, overwrite_manual=overwrite_manual
            ):
                succeeded_segments += 1
                continue

            if sp_rec.mode == "spreadsheet_map" and sp_rec.extracted is not None:
                rec = _persist_extracted_record(
                    session,
                    source_file,
                    segment_index=seg_idx,
                    extracted=sp_rec.extracted,
                    extraction_mode="spreadsheet_map",
                    raw_text=sp_rec.raw_text,
                    sheet_name=sp_rec.sheet_name,
                    row_number=sp_rec.row_number,
                )
                if sp_rec.extracted.bad_numeric_fields:
                    bad_numeric_by_record[rec.id] = dict(sp_rec.extracted.bad_numeric_fields)
                succeeded_segments += 1
                session.commit()
            else:
                try:
                    extracted = extract_document(
                        sp_rec.raw_text,
                        client=client,
                        prompt_path=prompt_path,
                    )
                    llm_calls += 1
                    rec = _persist_extracted_record(
                        session,
                        source_file,
                        segment_index=seg_idx,
                        extracted=extracted,
                        extraction_mode="gemini_text",
                        raw_text=sp_rec.raw_text,
                        sheet_name=sp_rec.sheet_name,
                        row_number=sp_rec.row_number,
                    )
                    if extracted.bad_numeric_fields:
                        bad_numeric_by_record[rec.id] = dict(extracted.bad_numeric_fields)
                    succeeded_segments += 1
                    session.commit()
                except TransientExtractionError as exc:
                    logger.error("Transient Gemini failure for %s: %s", source_file.id, exc)
                    _fail_file_and_job(
                        session,
                        source_file,
                        job,
                        code="EXTRACTION_TRANSIENT_ERROR",
                        message=str(exc),
                        stage="extract",
                    )
                    raise
                except ExtractionClientError as exc:
                    logger.error("Extraction failure for sheet %s: %s", sp_rec.sheet_name, exc)
                    failed_rec = _persist_failed_record(
                        session,
                        source_file,
                        segment_index=seg_idx,
                        raw_text=sp_rec.raw_text,
                        code="EXTRACTION_FAILED",
                        message=str(exc),
                        sheet_name=sp_rec.sheet_name,
                        row_number=sp_rec.row_number,
                    )
                    log_processing_event(
                        session,
                        source_file_id=source_file.id,
                        job_id=job.id,
                        record_id=failed_rec.id,
                        event_type="extraction_failed",
                        level="error",
                        stage="extract",
                        message=f"Spreadsheet template extraction failed on '{sp_rec.sheet_name}': {exc}",
                        details={"sheet_name": sp_rec.sheet_name, "row_number": sp_rec.row_number},
                    )
                    failed_segments += 1
                    session.commit()

        extract_ms = int((time.monotonic() - extract_start) * 1000)

        if succeeded_segments == 0 and failed_segments > 0:
            return _fail_file_and_job(
                session,
                source_file,
                job,
                code="EXTRACTION_FAILED",
                message="All spreadsheet segments failed extraction.",
                stage="extract",
            )

        # Stage 4: Validation & Cross-Checking
        source_file.status = "validating"
        job.stage = "validate"
        session.commit()

        validate_start = time.monotonic()
        val_metrics = validate_and_crosscheck_source_file(
            session,
            source_file,
            job_id=job.id,
            extra_issues_by_record=extra_issues_by_record,
            bad_numeric_by_record=bad_numeric_by_record,
            today=today,
        )
        validate_ms = int((time.monotonic() - validate_start) * 1000)
        embedded_records, embed_ms = _run_embedding_stage(
            session, source_file, job, client, settings
        )
        total_ms = int((time.monotonic() - started) * 1000)

        source_file.status = "partial_failed" if failed_segments > 0 else "completed"
        job.state = "succeeded"
        job.stage = "done"
        job.metrics_json = {
            "sheets": parsed_sheet_doc.total_sheets,
            "records": succeeded_segments,
            "failed_segments": failed_segments,
            "llm_calls": llm_calls,
            "embedded_records": embedded_records,
            "parse_ms": parse_ms,
            "extract_ms": extract_ms,
            "validate_ms": validate_ms,
            "embed_ms": embed_ms,
            "total_ms": total_ms,
            **val_metrics,
        }
        job.finished_at = _utcnow()
        log_processing_event(
            session,
            source_file_id=source_file.id,
            job_id=job.id,
            event_type="job_completed",
            level="info",
            stage="done",
            message=(
                f"Completed '{source_file.original_filename}' ({source_file.status}) "
                f"in {total_ms}ms."
            ),
            details=job.metrics_json,
        )
        session.commit()
        return source_file

    # -----------------------------------------------------------------------
    # Branch B: PDFs and Images (JPG, PNG, single/multi-frame TIFF)
    # -----------------------------------------------------------------------
    page_inputs: list[PageInput] = []

    if source_file.source_kind == "pdf":
        def on_pdf_page(page: ParsedPage, total_pages: int) -> None:
            _upsert_file_unit(
                session,
                source_file.id,
                existing_unit_indices,
                unit_index=page.page_number,
                unit_label=f"page:{page.page_number}",
                extraction_method=page.extraction_method,
                ocr_confidence=page.ocr_confidence,
                raw_text=page.text,
                meta_json=page.meta,
            )
            source_file.total_units = total_pages
            source_file.processed_units = page.page_number
            session.commit()

        try:
            parsed_pdf = extract_pdf_pages(
                stored_path,
                window_pages=settings.pdf_parse_window_pages,
                max_pages=settings.max_pages_per_file,
                ocr_min_digital_chars=settings.ocr_min_digital_chars,
                ocr_render_dpi=settings.ocr_render_dpi,
                vision_confidence_threshold=settings.ocr_vision_fallback_threshold,
                numeric_confidence_threshold=settings.ocr_numeric_confidence_threshold,
                enable_ocr_fallback=True,
                on_page_parsed=on_pdf_page,
            )
        except PDFParseError as exc:
            logger.warning("Deterministic PDF parse failure for %s: %s", source_file.id, exc.message)
            return _fail_file_and_job(
                session,
                source_file,
                job,
                code=exc.code,
                message=exc.message,
                stage="parse",
            )

        for page in parsed_pdf.pages:
            if page.extraction_method == "ocr_tesseract":
                ocr_pages += 1
            else:
                digital_pages += 1
            page_inputs.append(
                PageInput(
                    page_number=page.page_number,
                    text=page.text,
                    extraction_method=page.extraction_method,
                    ocr_confidence=page.ocr_confidence,
                    needs_vision=page.needs_vision,
                    error=page.error,
                )
            )
    elif source_file.source_kind == "image":
        def on_image_page(page: ParsedImagePage, total_pages: int) -> None:
            _upsert_file_unit(
                session,
                source_file.id,
                existing_unit_indices,
                unit_index=page.page_number,
                unit_label=f"page:{page.page_number}",
                extraction_method=page.extraction_method,
                ocr_confidence=page.ocr_confidence,
                raw_text=page.text,
                meta_json=page.meta,
            )
            source_file.total_units = total_pages
            source_file.processed_units = page.page_number
            session.commit()

        try:
            parsed_img = extract_image_file(
                stored_path,
                max_pages=settings.max_pages_per_file,
                vision_confidence_threshold=settings.ocr_vision_fallback_threshold,
                numeric_confidence_threshold=settings.ocr_numeric_confidence_threshold,
                on_page_parsed=on_image_page,
            )
        except ImageParseError as exc:
            logger.warning("Deterministic image parse failure for %s: %s", source_file.id, exc.message)
            return _fail_file_and_job(
                session,
                source_file,
                job,
                code=exc.code,
                message=exc.message,
                stage="parse",
            )

        ocr_pages = parsed_img.total_pages
        for page in parsed_img.pages:
            page_inputs.append(
                PageInput(
                    page_number=page.page_number,
                    text=page.text,
                    extraction_method=page.extraction_method,
                    ocr_confidence=page.ocr_confidence,
                    needs_vision=page.needs_vision,
                    error=page.error,
                )
            )
    else:
        return _fail_file_and_job(
            session,
            source_file,
            job,
            code="UNSUPPORTED_FILE_TYPE",
            message=f"Unsupported source kind: {source_file.source_kind}",
            stage="parse",
        )

    parse_ms = int((time.monotonic() - parse_start) * 1000)
    log_processing_event(
        session,
        source_file_id=source_file.id,
        job_id=job.id,
        event_type="parse_completed",
        level="info",
        stage="parse",
        message=(
            f"Parsed {len(page_inputs)} page(s) "
            f"(digital={digital_pages}, ocr={ocr_pages}) in {parse_ms}ms."
        ),
        details={"digital_pages": digital_pages, "ocr_pages": ocr_pages, "parse_ms": parse_ms},
    )

    # Stage 2: Deterministic multi-invoice splitting
    job.stage = "split"
    segments: list[DocumentSegment] = split_pages_into_segments(
        page_inputs,
        max_pages_per_invoice=settings.max_pages_per_invoice,
    )
    if not segments:
        return _fail_file_and_job(
            session,
            source_file,
            job,
            code="EMPTY_DOCUMENT",
            message="No readable invoice or receipt pages were found in the file.",
            stage="split",
        )

    log_processing_event(
        session,
        source_file_id=source_file.id,
        job_id=job.id,
        event_type="split_completed",
        level="info",
        stage="split",
        message=f"Split {len(page_inputs)} page(s) into {len(segments)} document segment(s).",
        details={"segments": len(segments)},
    )

    source_file.status = "extracting"
    job.stage = "extract"
    session.commit()

    # Stage 3: Per-segment extraction (1 Gemini call per invoice, with capped vision fallback)
    extract_start = time.monotonic()
    client = genai_client or GoogleGenAIClient(settings)
    prompt_path = Path(settings.extraction_prompt_path)

    for seg in segments:
        if seg.error is not None:
            failed_rec = _persist_failed_record(
                session,
                source_file,
                segment_index=seg.segment_index,
                raw_text=seg.combined_text,
                code="PAGE_PARSE_FAILED",
                message=seg.error,
                page_start=seg.page_start,
                page_end=seg.page_end,
            )
            log_processing_event(
                session,
                source_file_id=source_file.id,
                job_id=job.id,
                record_id=failed_rec.id,
                event_type="page_parse_failed",
                level="error",
                stage="parse",
                message=f"Segment {seg.segment_index} failed page parsing: {seg.error}",
                details={"page_start": seg.page_start, "page_end": seg.page_end},
            )
            failed_segments += 1
            session.commit()
            continue

        existing_rec = session.scalar(
            select(Record).where(
                Record.source_file_id == source_file.id,
                Record.segment_index == seg.segment_index,
            )
        )
        if _should_skip_existing_record(
            existing_rec, mode=mode, overwrite_manual=overwrite_manual
        ):
            succeeded_segments += 1
            continue

        extra_findings: list[ValidationFinding] = []
        for warn in seg.warnings:
            if warn == "SEGMENT_OVERSIZED":
                extra_findings.append(
                    ValidationFinding(
                        code="SEGMENT_OVERSIZED",
                        severity="warning",
                        field=None,
                        message=(
                            f"Segment reached max page limit ({settings.max_pages_per_invoice} pages) "
                            "and was split."
                        ),
                    )
                )

        images: list[tuple[bytes, str]] = []
        extraction_mode = "gemini_text"
        if seg.needs_vision:
            remaining_budget = settings.vision_max_pages_per_job - vision_pages_used
            if remaining_budget > 0:
                target_pages = seg.vision_page_numbers[
                    : min(settings.vision_max_pages_per_invoice, remaining_budget)
                ]
                try:
                    images = _render_pages_for_vision(
                        stored_path,
                        source_file.source_kind,
                        target_pages,
                        settings.ocr_render_dpi,
                    )
                    if images:
                        vision_pages_used += len(images)
                        extraction_mode = "gemini_vision"
                        log_processing_event(
                            session,
                            source_file_id=source_file.id,
                            job_id=job.id,
                            event_type="vision_fallback_triggered",
                            level="info",
                            stage="extract",
                            message=(
                                f"Segment {seg.segment_index} triggered vision fallback "
                                f"(low OCR confidence) on page(s) {target_pages}."
                            ),
                            details={
                                "segment_index": seg.segment_index,
                                "reason": "low_ocr_confidence",
                                "pages": target_pages,
                            },
                        )
                except Exception as exc:
                    logger.warning(
                        "Failed rendering vision fallback PNG for %s segment %d: %s",
                        source_file.id,
                        seg.segment_index,
                        exc,
                    )
                    images.clear()
                    extra_findings.append(
                        ValidationFinding(
                            code="LOW_OCR_CONFIDENCE",
                            severity="warning",
                            field=None,
                            message=f"Low OCR confidence and vision image rendering failed: {exc}",
                        )
                    )
            else:
                extra_findings.append(
                    ValidationFinding(
                        code="LOW_OCR_CONFIDENCE",
                        severity="warning",
                        field=None,
                        message="Low OCR confidence; per-job Gemini vision fallback limit reached.",
                    )
                )
                log_processing_event(
                    session,
                    source_file_id=source_file.id,
                    job_id=job.id,
                    event_type="vision_budget_exhausted",
                    level="warning",
                    stage="extract",
                    message=(
                        f"Segment {seg.segment_index} skipped vision fallback because "
                        f"VISION_MAX_PAGES_PER_JOB ({settings.vision_max_pages_per_job}) was reached."
                    ),
                    details={"segment_index": seg.segment_index, "reason": "low_ocr_confidence"},
                )

        try:
            extracted = extract_document(
                seg.combined_text,
                client=client,
                prompt_path=prompt_path,
                images=images or None,
            )
            llm_calls += 1
        except TransientExtractionError as exc:
            logger.error("Transient Gemini failure for %s: %s", source_file.id, exc)
            _fail_file_and_job(
                session,
                source_file,
                job,
                code="EXTRACTION_TRANSIENT_ERROR",
                message=str(exc),
                stage="extract",
            )
            raise
        except ExtractionClientError as exc:
            logger.error(
                "Non-retryable extraction failure for %s segment %d: %s",
                source_file.id,
                seg.segment_index,
                exc,
            )
            failed_rec = _persist_failed_record(
                session,
                source_file,
                segment_index=seg.segment_index,
                raw_text=seg.combined_text,
                code="EXTRACTION_FAILED",
                message=str(exc),
                page_start=seg.page_start,
                page_end=seg.page_end,
            )
            log_processing_event(
                session,
                source_file_id=source_file.id,
                job_id=job.id,
                record_id=failed_rec.id,
                event_type="extraction_failed",
                level="error",
                stage="extract",
                message=f"Segment {seg.segment_index} failed extraction: {exc}",
                details={"segment_index": seg.segment_index},
            )
            failed_segments += 1
            session.commit()
            continue
        finally:
            images.clear()

        # Capped vision fallback when an OCR page extracted via text is missing a required field
        ocr_page_numbers = [
            p.page_number for p in seg.pages if p.extraction_method == "ocr_tesseract"
        ]
        if extraction_mode == "gemini_text" and ocr_page_numbers:
            missing_req = get_missing_required_fields(extracted)
            if missing_req:
                remaining_budget = settings.vision_max_pages_per_job - vision_pages_used
                if remaining_budget > 0:
                    target_pages = ocr_page_numbers[
                        : min(settings.vision_max_pages_per_invoice, remaining_budget)
                    ]
                    retry_images: list[tuple[bytes, str]] = []
                    try:
                        retry_images = _render_pages_for_vision(
                            stored_path,
                            source_file.source_kind,
                            target_pages,
                            settings.ocr_render_dpi,
                        )
                        if retry_images:
                            vision_pages_used += len(retry_images)
                            log_processing_event(
                                session,
                                source_file_id=source_file.id,
                                job_id=job.id,
                                event_type="vision_fallback_missing_field",
                                level="info",
                                stage="extract",
                                message=(
                                    f"Segment {seg.segment_index} missing required field(s) "
                                    f"{missing_req} from OCR text; retrying with Gemini vision "
                                    f"on page(s) {target_pages}."
                                ),
                                details={
                                    "segment_index": seg.segment_index,
                                    "missing_fields": missing_req,
                                    "pages": target_pages,
                                },
                            )
                            extracted = extract_document(
                                seg.combined_text,
                                client=client,
                                prompt_path=prompt_path,
                                images=retry_images,
                            )
                            llm_calls += 1
                            extraction_mode = "gemini_vision"
                    except TransientExtractionError as exc:
                        logger.error(
                            "Transient Gemini failure during missing-field vision fallback for %s: %s",
                            source_file.id,
                            exc,
                        )
                        _fail_file_and_job(
                            session,
                            source_file,
                            job,
                            code="EXTRACTION_TRANSIENT_ERROR",
                            message=str(exc),
                            stage="extract",
                        )
                        raise
                    except Exception as exc:
                        logger.warning(
                            "Missing-field vision fallback failed for %s segment %d: %s",
                            source_file.id,
                            seg.segment_index,
                            exc,
                        )
                        log_processing_event(
                            session,
                            source_file_id=source_file.id,
                            job_id=job.id,
                            event_type="vision_fallback_failed",
                            level="warning",
                            stage="extract",
                            message=(
                                f"Segment {seg.segment_index} vision fallback for missing "
                                f"field(s) {missing_req} failed: {exc}"
                            ),
                            details={"segment_index": seg.segment_index, "missing_fields": missing_req},
                        )
                    finally:
                        retry_images.clear()
                else:
                    log_processing_event(
                        session,
                        source_file_id=source_file.id,
                        job_id=job.id,
                        event_type="vision_budget_exhausted",
                        level="warning",
                        stage="extract",
                        message=(
                            f"Segment {seg.segment_index} missing required field(s) {missing_req} "
                            f"from OCR page(s) but VISION_MAX_PAGES_PER_JOB "
                            f"({settings.vision_max_pages_per_job}) was reached."
                        ),
                        details={
                            "segment_index": seg.segment_index,
                            "missing_fields": missing_req,
                        },
                    )
                    if not any(f.code == "LOW_OCR_CONFIDENCE" for f in extra_findings):
                        extra_findings.append(
                            ValidationFinding(
                                code="LOW_OCR_CONFIDENCE",
                                severity="warning",
                                field=missing_req[0],
                                message=(
                                    f"Missing required field(s) ({', '.join(missing_req)}) from OCR text; "
                                    "per-job Gemini vision fallback limit reached."
                                ),
                            )
                        )

        rec = _persist_extracted_record(
            session,
            source_file,
            segment_index=seg.segment_index,
            extracted=extracted,
            extraction_mode=extraction_mode,
            raw_text=seg.combined_text,
            page_start=seg.page_start,
            page_end=seg.page_end,
        )
        if extra_findings:
            extra_issues_by_record[rec.id] = extra_findings
        if extracted.bad_numeric_fields:
            bad_numeric_by_record[rec.id] = dict(extracted.bad_numeric_fields)
        succeeded_segments += 1
        session.commit()

    extract_ms = int((time.monotonic() - extract_start) * 1000)

    if succeeded_segments == 0 and failed_segments > 0:
        return _fail_file_and_job(
            session,
            source_file,
            job,
            code="EXTRACTION_FAILED",
            message="All document segments failed extraction.",
            stage="extract",
        )

    # Stage 4: Pure validation, duplicate detection, and cross-checking
    source_file.status = "validating"
    job.stage = "validate"
    session.commit()

    validate_start = time.monotonic()
    val_metrics = validate_and_crosscheck_source_file(
        session,
        source_file,
        job_id=job.id,
        extra_issues_by_record=extra_issues_by_record,
        bad_numeric_by_record=bad_numeric_by_record,
        today=today,
    )
    validate_ms = int((time.monotonic() - validate_start) * 1000)
    embedded_records, embed_ms = _run_embedding_stage(
        session, source_file, job, client, settings
    )
    total_ms = int((time.monotonic() - started) * 1000)

    source_file.status = "partial_failed" if failed_segments > 0 else "completed"
    source_file.error_code = None
    source_file.error_message = None

    job.state = "succeeded"
    job.stage = "done"
    job.metrics_json = {
        "digital_pages": digital_pages,
        "ocr_pages": ocr_pages,
        "vision_pages": vision_pages_used,
        "segments": len(segments),
        "failed_segments": failed_segments,
        "llm_calls": llm_calls,
        "embedded_records": embedded_records,
        "parse_ms": parse_ms,
        "extract_ms": extract_ms,
        "validate_ms": validate_ms,
        "embed_ms": embed_ms,
        "total_ms": total_ms,
        **val_metrics,
    }
    job.finished_at = _utcnow()
    log_processing_event(
        session,
        source_file_id=source_file.id,
        job_id=job.id,
        event_type="job_completed",
        level="info",
        stage="done",
        message=(
            f"Completed '{source_file.original_filename}' ({source_file.status}) "
            f"in {total_ms}ms."
        ),
        details=job.metrics_json,
    )
    session.commit()

    logger.info(
        "Completed document %s (%s) in %dms (segments=%d, ocr=%d, vision=%d, llm=%d, errors=%d)",
        source_file.id,
        source_file.original_filename,
        total_ms,
        len(segments),
        ocr_pages,
        vision_pages_used,
        llm_calls,
        val_metrics["errors"],
    )
    return source_file


def process_document_job(
    source_file_id: str,
    job_id: str,
    mode: str = "failed_only",
    overwrite_manual: bool = False,
) -> None:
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
            mode=mode,
            overwrite_manual=overwrite_manual,
        )
    finally:
        session.close()
