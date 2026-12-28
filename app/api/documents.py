"""Authenticated document upload, status, and extraction result endpoints."""

from __future__ import annotations

import io
import uuid
from pathlib import Path

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse, Response
from PIL import Image, ImageOps
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import EnqueueFn, get_enqueue_fn, invoke_enqueue, require_api_key
from app.config import Settings, get_settings
from app.db import get_db
from app.models import CrossCheck, ProcessingEvent, ProcessingJob, Record, SourceFile
from app.parsing.pdf import PDFParseError, render_pdf_page_preview_png
from app.parsing.sniff import UploadValidationError, save_validated_upload
from app.schemas import (
    CrossCheckResponse,
    DocumentListResponse,
    DocumentResultResponse,
    DocumentStatusResponse,
    DocumentUploadItem,
    DocumentUploadResponse,
    JobSummaryResponse,
    LineItemResponse,
    ProcessingEventResponse,
    RecordResponse,
    RecordRevisionResponse,
    ReprocessRequest,
    ReprocessResponse,
    ValidationIssueResponse,
    format_money,
    format_quantity,
)
from app.validation.service import log_processing_event
from app.validation.types import RecordSnapshot

router = APIRouter(
    prefix="/documents",
    tags=["documents"],
    dependencies=[Depends(require_api_key)],
)


def to_event_response(ev: ProcessingEvent) -> ProcessingEventResponse:
    return ProcessingEventResponse(
        id=ev.id,
        source_file_id=ev.source_file_id,
        job_id=ev.job_id,
        record_id=ev.record_id,
        event_type=ev.event_type,
        level=ev.level,
        stage=ev.stage,
        message=ev.message,
        details=dict(ev.details_json or {}),
        created_at=ev.created_at,
    )


def _to_status_response(source_file: SourceFile) -> DocumentStatusResponse:
    jobs = [
        JobSummaryResponse(
            id=job.id,
            rq_job_id=job.rq_job_id,
            attempt=job.attempt,
            trigger=job.trigger,
            state=job.state,
            stage=job.stage,
            metrics=job.metrics_json or {},
            error_message=job.error_message,
            started_at=job.started_at,
            finished_at=job.finished_at,
            created_at=job.created_at,
        )
        for job in source_file.jobs
    ]
    events = [to_event_response(ev) for ev in source_file.events]
    needs_review_count = sum(1 for rec in source_file.records if rec.needs_review)
    return DocumentStatusResponse(
        id=source_file.id,
        original_filename=source_file.original_filename,
        source_kind=source_file.source_kind,
        file_ext=source_file.file_ext,
        size_bytes=source_file.size_bytes,
        status=source_file.status,
        total_units=source_file.total_units,
        processed_units=source_file.processed_units,
        record_count=len(source_file.records),
        needs_review_count=needs_review_count,
        error_code=source_file.error_code,
        error_message=source_file.error_message,
        jobs=jobs,
        events=events,
        created_at=source_file.created_at,
        updated_at=source_file.updated_at,
    )


def load_crosschecks_by_record(
    db: Session,
    record_ids: list[uuid.UUID],
) -> dict[uuid.UUID, list[CrossCheckResponse]]:
    if not record_ids:
        return {}
    rows = db.scalars(
        select(CrossCheck).where(
            or_(
                CrossCheck.source_record_id.in_(record_ids),
                CrossCheck.target_record_id.in_(record_ids),
            )
        )
    ).all()
    if not rows:
        return {}

    counterpart_ids: set[uuid.UUID] = set()
    for row in rows:
        counterpart_ids.add(row.source_record_id)
        counterpart_ids.add(row.target_record_id)

    counterpart_records = db.scalars(
        select(Record)
        .where(Record.id.in_(counterpart_ids))
        .options(selectinload(Record.source_file))
    ).all()
    labels = {
        rec.id: RecordSnapshot.from_orm(rec).display_label()
        for rec in counterpart_records
    }

    by_record: dict[uuid.UUID, list[CrossCheckResponse]] = {rid: [] for rid in record_ids}
    for row in rows:
        if row.source_record_id in by_record:
            by_record[row.source_record_id].append(
                CrossCheckResponse(
                    id=row.id,
                    check_kind=row.check_kind,
                    match_tier=row.match_tier,
                    match_confidence=str(row.match_confidence),
                    outcome=row.outcome,
                    counterpart_record_id=row.target_record_id,
                    counterpart_label=labels.get(row.target_record_id),
                    diff=dict(row.diff_json or {}),
                )
            )
        if row.target_record_id in by_record:
            by_record[row.target_record_id].append(
                CrossCheckResponse(
                    id=row.id,
                    check_kind=row.check_kind,
                    match_tier=row.match_tier,
                    match_confidence=str(row.match_confidence),
                    outcome=row.outcome,
                    counterpart_record_id=row.source_record_id,
                    counterpart_label=labels.get(row.source_record_id),
                    diff=dict(row.diff_json or {}),
                )
            )
    return by_record


def to_record_response(
    record: Record,
    original_filename: str,
    *,
    cross_checks: list[CrossCheckResponse] | None = None,
    events: list[ProcessingEventResponse] | None = None,
) -> RecordResponse:
    return RecordResponse(
        id=record.id,
        source_file_id=record.source_file_id,
        original_filename=original_filename,
        segment_index=record.segment_index,
        source_kind=record.source_kind,
        page_start=record.page_start,
        page_end=record.page_end,
        sheet_name=record.sheet_name,
        row_number=record.row_number,
        document_type=record.document_type,
        extraction_mode=record.extraction_mode,
        extraction_status=record.extraction_status,
        validation_status=record.validation_status,
        needs_review=record.needs_review,
        is_manually_corrected=record.is_manually_corrected,
        invoice_number=record.invoice_number,
        invoice_date=record.invoice_date,
        invoice_date_raw=record.invoice_date_raw,
        supplier_name=record.supplier_name,
        customer_name=record.customer_name,
        currency=record.currency.strip() if isinstance(record.currency, str) else None,
        subtotal=format_money(record.subtotal),
        tax=format_money(record.tax),
        discount=format_money(record.discount),
        shipping=format_money(record.shipping),
        total=format_money(record.total),
        line_items=[
            LineItemResponse(
                line_index=item.line_index,
                description=item.description,
                quantity=format_quantity(item.quantity),
                unit_price=format_money(item.unit_price),
                amount=format_money(item.amount),
            )
            for item in record.line_items
        ],
        uncertain_fields=list(record.uncertain_fields or []),
        evidence=dict(record.evidence_json or {}),
        validation_issues=[
            ValidationIssueResponse(
                code=issue.code,
                severity=issue.severity,
                field=issue.field_name,
                message=issue.message,
                expected_value=issue.expected_value,
                actual_value=issue.actual_value,
                related_record_id=issue.related_record_id,
            )
            for issue in record.validation_issues
        ],
        cross_checks=list(cross_checks or []),
        revisions=[
            RecordRevisionResponse(
                id=rev.id,
                changed_fields=dict(rev.changed_fields_json or {}),
                note=rev.note,
                created_at=rev.created_at,
            )
            for rev in record.revisions
        ],
        events=list(events or []),
        raw_text=record.raw_text,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


@router.post("", response_model=DocumentUploadResponse, status_code=status.HTTP_202_ACCEPTED)
async def upload_documents(
    file: UploadFile | None = File(default=None),
    files: list[UploadFile] | None = File(default=None),
    force: bool = Query(default=False, description="Bypass SHA-256 deduplication."),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    enqueue_fn: EnqueueFn = Depends(get_enqueue_fn),
) -> DocumentUploadResponse:
    """Accept one or more PDF, image (JPG/PNG/TIFF), or spreadsheet (XLSX/XLS/CSV) uploads."""
    uploads: list[UploadFile] = []
    if file is not None:
        uploads.append(file)
    if files:
        uploads.extend(files)
    if not uploads:
        raise UploadValidationError(
            code="MISSING_FILE",
            message="Provide at least one file in multipart form field 'file' or 'files'.",
            status_code=400,
        )
    if len(uploads) > settings.max_files_per_upload:
        raise UploadValidationError(
            code="TOO_MANY_FILES",
            message=f"Upload contains {len(uploads)} files, exceeding limit of {settings.max_files_per_upload}.",
            status_code=400,
        )

    items: list[DocumentUploadItem] = []
    is_batch = len(uploads) > 1

    for upload in uploads:
        try:
            saved = await save_validated_upload(
                upload,
                upload_dir=settings.upload_path,
                max_upload_bytes=settings.max_upload_bytes,
                max_archive_uncompressed_bytes=settings.max_archive_uncompressed_bytes,
                max_archive_expansion_ratio=settings.max_archive_expansion_ratio,
                max_archive_entries=settings.max_archive_entries,
            )
        except UploadValidationError as exc:
            log_processing_event(
                db,
                event_type="upload_rejected",
                level="error",
                stage="upload",
                message=f"Rejected upload '{upload.filename or 'unknown'}' ({exc.code}): {exc.message}",
                details={"filename": upload.filename or "unknown", "code": exc.code},
            )
            db.commit()
            if not is_batch:
                raise
            items.append(
                DocumentUploadItem(
                    id=None,
                    original_filename=upload.filename or "unknown",
                    source_kind=None,
                    status="failed",
                    job_id=None,
                    deduplicated=False,
                    error_code=exc.code,
                    error_message=exc.message,
                )
            )
            continue

        if not force:
            existing = db.scalar(
                select(SourceFile)
                .where(
                    SourceFile.sha256 == saved.sha256,
                    SourceFile.status.in_(
                        [
                            "queued",
                            "parsing",
                            "extracting",
                            "validating",
                            "completed",
                            "partial_failed",
                        ]
                    ),
                )
                .order_by(SourceFile.created_at.desc())
                .limit(1)
            )
            if existing is not None:
                saved.stored_path.unlink(missing_ok=True)
                latest_job = db.scalar(
                    select(ProcessingJob)
                    .where(ProcessingJob.source_file_id == existing.id)
                    .order_by(ProcessingJob.created_at.desc())
                    .limit(1)
                )
                log_processing_event(
                    db,
                    source_file_id=existing.id,
                    job_id=latest_job.id if latest_job else None,
                    event_type="duplicate_file_detected",
                    level="warning",
                    stage="upload",
                    message=(
                        f"Uploaded file '{saved.original_filename}' matches existing file "
                        f"'{existing.original_filename}' by SHA-256."
                    ),
                    details={
                        "uploaded_filename": saved.original_filename,
                        "matched_file_id": str(existing.id),
                        "sha256": saved.sha256,
                    },
                )
                db.commit()
                items.append(
                    DocumentUploadItem(
                        id=existing.id,
                        original_filename=existing.original_filename,
                        source_kind=existing.source_kind,
                        status=existing.status,
                        job_id=latest_job.id if latest_job else None,
                        deduplicated=True,
                    )
                )
                continue

        source_file = SourceFile(
            id=saved.file_id,
            original_filename=saved.original_filename,
            stored_path=str(saved.stored_path),
            mime_type=saved.mime_type,
            file_ext=saved.file_ext,
            source_kind=saved.source_kind,
            sha256=saved.sha256,
            size_bytes=saved.size_bytes,
            status="queued",
        )
        job = ProcessingJob(
            id=uuid.uuid4(),
            source_file_id=source_file.id,
            attempt=1,
            trigger="upload",
            state="queued",
            stage="queued",
        )
        db.add(source_file)
        db.add(job)
        db.flush()
        log_processing_event(
            db,
            source_file_id=source_file.id,
            job_id=job.id,
            event_type="upload_accepted",
            level="info",
            stage="upload",
            message=f"Accepted upload '{saved.original_filename}' ({saved.size_bytes} bytes).",
            details={
                "filename": saved.original_filename,
                "source_kind": saved.source_kind,
                "file_ext": saved.file_ext,
                "size_bytes": saved.size_bytes,
                "force": force,
            },
        )
        db.commit()

        try:
            rq_job_id = enqueue_fn(source_file.id, job.id, settings)
        except Exception as exc:
            source_file.status = "failed"
            source_file.error_code = "QUEUE_UNAVAILABLE"
            source_file.error_message = f"Failed to enqueue background job: {exc}"
            job.state = "failed"
            job.error_message = str(exc)
            log_processing_event(
                db,
                source_file_id=source_file.id,
                job_id=job.id,
                event_type="enqueue_failed",
                level="error",
                stage="upload",
                message=f"Failed to enqueue background job: {exc}",
                details={"code": "QUEUE_UNAVAILABLE"},
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "code": "QUEUE_UNAVAILABLE",
                    "message": "Background job queue is temporarily unavailable.",
                },
            ) from exc

        job.rq_job_id = rq_job_id
        db.commit()

        items.append(
            DocumentUploadItem(
                id=source_file.id,
                original_filename=source_file.original_filename,
                source_kind=source_file.source_kind,
                status=source_file.status,
                job_id=job.id,
                deduplicated=False,
            )
        )

    primary = next((item for item in items if item.id is not None), items[0])
    return DocumentUploadResponse(
        id=primary.id,
        original_filename=primary.original_filename,
        source_kind=primary.source_kind,
        status=primary.status,
        job_id=primary.job_id,
        deduplicated=primary.deduplicated,
        error_code=primary.error_code,
        error_message=primary.error_message,
        documents=items,
    )


@router.get("", response_model=DocumentListResponse)
def list_documents(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> DocumentListResponse:
    """List uploaded documents and their processing status."""
    count_stmt = select(func.count()).select_from(SourceFile)
    stmt = (
        select(SourceFile)
        .options(
            selectinload(SourceFile.jobs),
            selectinload(SourceFile.records),
            selectinload(SourceFile.events),
        )
        .order_by(SourceFile.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    if status_filter:
        count_stmt = count_stmt.where(SourceFile.status == status_filter)
        stmt = stmt.where(SourceFile.status == status_filter)

    total = db.scalar(count_stmt) or 0
    rows = db.scalars(stmt).all()
    return DocumentListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=[_to_status_response(row) for row in rows],
    )


@router.get("/{document_id}", response_model=DocumentStatusResponse)
def get_document_status(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> DocumentStatusResponse:
    """Get processing status, page progress, events, and job history for a document."""
    source_file = db.scalar(
        select(SourceFile)
        .where(SourceFile.id == document_id)
        .options(
            selectinload(SourceFile.jobs),
            selectinload(SourceFile.records),
            selectinload(SourceFile.events),
        )
    )
    if source_file is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "NOT_FOUND",
                "message": f"Document '{document_id}' was not found.",
            },
        )
    return _to_status_response(source_file)


@router.get("/{document_id}/result", response_model=DocumentResultResponse)
def get_document_result(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> DocumentResultResponse:
    """Get extracted structured JSON result(s), validation issues, and cross-checks."""
    source_file = db.scalar(
        select(SourceFile)
        .where(SourceFile.id == document_id)
        .options(
            selectinload(SourceFile.records).selectinload(Record.line_items),
            selectinload(SourceFile.records).selectinload(Record.validation_issues),
            selectinload(SourceFile.records).selectinload(Record.revisions),
        )
    )
    if source_file is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "NOT_FOUND",
                "message": f"Document '{document_id}' was not found.",
            },
        )

    rec_ids = [rec.id for rec in source_file.records]
    cc_by_record = load_crosschecks_by_record(db, rec_ids)
    records = [
        to_record_response(
            record,
            source_file.original_filename,
            cross_checks=cc_by_record.get(record.id, []),
        )
        for record in source_file.records
    ]
    return DocumentResultResponse(
        document_id=source_file.id,
        original_filename=source_file.original_filename,
        status=source_file.status,
        error_code=source_file.error_code,
        error_message=source_file.error_message,
        record_count=len(records),
        result=records[0] if records else None,
        records=records,
    )


@router.get("/{document_id}/download")
def download_document(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> FileResponse:
    """Download the raw uploaded file safely with attachment and nosniff headers."""
    source_file = db.get(SourceFile, document_id)
    if source_file is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "NOT_FOUND",
                "message": f"Document '{document_id}' was not found.",
            },
        )
    file_path = Path(source_file.stored_path)
    if not file_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "FILE_MISSING",
                "message": "Stored document file is no longer available on disk.",
            },
        )
    return FileResponse(
        path=file_path,
        media_type=source_file.mime_type,
        filename=source_file.original_filename,
        headers={
            "Content-Disposition": f'attachment; filename="{source_file.original_filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{document_id}/preview")
def preview_document_page(
    document_id: uuid.UUID,
    page: int = Query(default=1, ge=1, description="1-based page or image frame number."),
    db: Session = Depends(get_db),
) -> Response:
    """Render a single PDF page or image/TIFF frame as PNG for authenticated UI preview."""
    source_file = db.get(SourceFile, document_id)
    if source_file is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "NOT_FOUND",
                "message": f"Document '{document_id}' was not found.",
            },
        )
    if source_file.source_kind == "spreadsheet":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "PREVIEW_NOT_SUPPORTED",
                "message": "Image preview is only available for PDF and image documents.",
            },
        )
    file_path = Path(source_file.stored_path)
    if not file_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "FILE_MISSING",
                "message": "Stored document file is no longer available on disk.",
            },
        )

    if source_file.source_kind == "pdf":
        try:
            png_bytes, total_pages = render_pdf_page_preview_png(file_path, page, dpi=144)
        except PDFParseError as exc:
            status_code = (
                status.HTTP_404_NOT_FOUND
                if exc.code == "PAGE_NOT_FOUND"
                else status.HTTP_422_UNPROCESSABLE_CONTENT
            )
            raise HTTPException(
                status_code=status_code,
                detail={"code": exc.code, "message": exc.message},
            ) from exc
    else:
        try:
            with Image.open(file_path) as img:
                total_pages = int(getattr(img, "n_frames", 1))
                if page > total_pages:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail={
                            "code": "PAGE_NOT_FOUND",
                            "message": f"Requested frame {page} is out of range (1..{total_pages}).",
                        },
                    )
                if total_pages > 1:
                    img.seek(page - 1)
                frame = img.copy()
                if total_pages == 1:
                    frame = ImageOps.exif_transpose(frame)
                if frame.mode not in ("RGB", "RGBA"):
                    frame = frame.convert("RGB")
                buf = io.BytesIO()
                frame.save(buf, format="PNG")
                png_bytes = buf.getvalue()
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "code": "PREVIEW_FAILED",
                    "message": f"Unable to render image preview: {exc}",
                },
            ) from exc

    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            "X-Content-Type-Options": "nosniff",
            "X-Total-Pages": str(total_pages),
            "Cache-Control": "private, max-age=300",
        },
    )


ACTIVE_PROCESSING_STATUSES = frozenset({"queued", "parsing", "extracting", "validating"})


def _enqueue_reprocess(
    document_id: uuid.UUID,
    payload: ReprocessRequest,
    db: Session,
    settings: Settings,
    enqueue_fn: EnqueueFn,
) -> ReprocessResponse:
    source_file = db.scalar(
        select(SourceFile)
        .where(SourceFile.id == document_id)
        .options(selectinload(SourceFile.jobs))
    )
    if source_file is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "NOT_FOUND",
                "message": f"Document '{document_id}' was not found.",
            },
        )

    if source_file.status in ACTIVE_PROCESSING_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "DOCUMENT_ALREADY_PROCESSING",
                "message": f"Document '{document_id}' is currently '{source_file.status}' and cannot be retried yet.",
            },
        )

    if payload.mode == "failed_only" and source_file.status == "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "NO_FAILED_WORK",
                "message": (
                    f"Document '{document_id}' already completed without failed segments. "
                    "Use mode='full' to force full reprocessing."
                ),
            },
        )

    file_path = Path(source_file.stored_path)
    if not file_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "FILE_MISSING",
                "message": "Stored document file is no longer available on disk for reprocessing.",
            },
        )

    max_attempt = max((job.attempt for job in source_file.jobs), default=0)
    next_attempt = max_attempt + 1
    previous_status = source_file.status

    new_job = ProcessingJob(
        id=uuid.uuid4(),
        source_file_id=source_file.id,
        attempt=next_attempt,
        trigger="manual_reprocess",
        state="queued",
        stage="queued",
    )
    source_file.status = "queued"
    source_file.error_code = None
    source_file.error_message = None
    db.add(new_job)
    db.flush()
    log_processing_event(
        db,
        source_file_id=source_file.id,
        job_id=new_job.id,
        event_type="reprocess_requested",
        level="info",
        stage="queued",
        message=(
            f"Queued retry attempt {next_attempt} for '{source_file.original_filename}' "
            f"(previous_status={previous_status}, mode={payload.mode})."
        ),
        details={
            "previous_status": previous_status,
            "attempt": next_attempt,
            "mode": payload.mode,
            "overwrite_manual": payload.overwrite_manual,
        },
    )
    db.commit()

    try:
        rq_job_id = invoke_enqueue(
            enqueue_fn,
            source_file.id,
            new_job.id,
            settings,
            mode=payload.mode,
            overwrite_manual=payload.overwrite_manual,
        )
    except Exception as exc:
        source_file.status = "failed"
        source_file.error_code = "QUEUE_UNAVAILABLE"
        source_file.error_message = f"Failed to enqueue reprocess job: {exc}"
        new_job.state = "failed"
        new_job.error_message = str(exc)
        log_processing_event(
            db,
            source_file_id=source_file.id,
            job_id=new_job.id,
            event_type="enqueue_failed",
            level="error",
            stage="queued",
            message=f"Failed to enqueue reprocess job: {exc}",
            details={"code": "QUEUE_UNAVAILABLE"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "QUEUE_UNAVAILABLE",
                "message": "Background job queue is temporarily unavailable.",
            },
        ) from exc

    new_job.rq_job_id = rq_job_id
    db.commit()

    return ReprocessResponse(
        document_id=source_file.id,
        job_id=new_job.id,
        attempt=next_attempt,
        status=source_file.status,
        mode=payload.mode,
        overwrite_manual=payload.overwrite_manual,
    )


@router.post(
    "/{document_id}/reprocess",
    response_model=ReprocessResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def reprocess_document(
    document_id: uuid.UUID,
    payload: ReprocessRequest = Body(default_factory=ReprocessRequest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    enqueue_fn: EnqueueFn = Depends(get_enqueue_fn),
) -> ReprocessResponse:
    """Retry a failed or partial_failed document job (or force full reprocessing)."""
    return _enqueue_reprocess(document_id, payload, db, settings, enqueue_fn)


@router.post(
    "/{document_id}/retry",
    response_model=ReprocessResponse,
    status_code=status.HTTP_202_ACCEPTED,
    include_in_schema=False,
)
def retry_document(
    document_id: uuid.UUID,
    payload: ReprocessRequest = Body(default_factory=ReprocessRequest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    enqueue_fn: EnqueueFn = Depends(get_enqueue_fn),
) -> ReprocessResponse:
    """Alias for POST /documents/{document_id}/reprocess."""
    return _enqueue_reprocess(document_id, payload, db, settings, enqueue_fn)
