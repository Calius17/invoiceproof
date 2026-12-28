"""Database orchestration for validation, duplicates, cross-checking, and processing events."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from app.models import CrossCheck, ProcessingEvent, Record, SourceFile, ValidationIssue
from app.validation.crosscheck import crosscheck_findings_to_issues, crosscheck_records
from app.validation.duplicates import check_duplicate_invoices, check_likely_duplicates
from app.validation.rules import DEFAULT_MATH_TOLERANCE, determine_needs_review, validate_record
from app.validation.types import RecordSnapshot, ValidationFinding

# Issue codes owned by duplicate detection and cross-checking (recomputed across records on sync).
RELATIONAL_ISSUE_CODES: frozenset[str] = frozenset(
    {
        "DUPLICATE_INVOICE",
        "LIKELY_DUPLICATE",
        "CROSSCHECK_MISMATCH",
        "UNMATCHED_RECORD",
    }
)

# Worker-level issue codes preserved during single-record validation.
WORKER_ISSUE_CODES: frozenset[str] = frozenset(
    {
        "LOW_OCR_CONFIDENCE",
        "SEGMENT_OVERSIZED",
        "EXTRACTION_FAILED",
        "PAGE_PARSE_FAILED",
    }
)


def log_processing_event(
    session: Session,
    *,
    event_type: str,
    message: str,
    level: str = "info",
    stage: str | None = None,
    source_file_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None,
    record_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> ProcessingEvent:
    """Append an audit event to processing_events."""
    event = ProcessingEvent(
        source_file_id=source_file_id,
        job_id=job_id,
        record_id=record_id,
        event_type=event_type,
        level=level,
        stage=stage,
        message=message,
        details_json=dict(details or {}),
    )
    session.add(event)
    return event


def _persist_issues_for_record(
    session: Session,
    record: Record,
    findings: Sequence[ValidationFinding],
) -> None:
    session.execute(delete(ValidationIssue).where(ValidationIssue.record_id == record.id))
    for finding in findings:
        session.add(
            ValidationIssue(
                record_id=record.id,
                code=finding.code,
                severity=finding.severity,
                field_name=finding.field,
                message=finding.message,
                expected_value=finding.expected_value,
                actual_value=finding.actual_value,
                related_record_id=finding.related_record_id,
            )
        )
    session.flush()
    session.expire(record, ["validation_issues"])
    needs_review = determine_needs_review(findings, record.uncertain_fields or ())
    record.needs_review = needs_review
    record.validation_status = "needs_review" if needs_review else "valid"


def _orm_issues_to_findings(
    issues: Sequence[ValidationIssue],
    *,
    exclude_codes: frozenset[str] = frozenset(),
) -> list[ValidationFinding]:
    result: list[ValidationFinding] = []
    for issue in issues:
        if issue.code in exclude_codes:
            continue
        sev = "error" if issue.severity == "error" else "warning"
        result.append(
            ValidationFinding(
                code=issue.code,
                severity=sev,
                field=issue.field_name,
                message=issue.message,
                expected_value=issue.expected_value,
                actual_value=issue.actual_value,
                related_record_id=issue.related_record_id,
            )
        )
    return result


def validate_and_crosscheck_source_file(
    session: Session,
    source_file: SourceFile,
    *,
    job_id: uuid.UUID | None = None,
    extra_issues_by_record: Mapping[uuid.UUID, Sequence[ValidationFinding]] | None = None,
    bad_numeric_by_record: Mapping[uuid.UUID, Mapping[str, str]] | None = None,
    today: date | None = None,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> dict[str, Any]:
    """Run single-record validation, duplicate detection, and cross-checking and persist results.

    Updates ValidationIssue, CrossCheck, needs_review/validation_status on both the newly
    processed records and any counterpart records whose cross-check/duplicate status changed.
    """
    all_records = session.scalars(
        select(Record)
        .where(Record.extraction_status == "extracted")
        .options(
            selectinload(Record.line_items),
            selectinload(Record.source_file),
            selectinload(Record.validation_issues),
        )
        .execution_options(populate_existing=True)
    ).all()

    snapshots_by_id: dict[uuid.UUID, RecordSnapshot] = {
        rec.id: RecordSnapshot.from_orm(rec) for rec in all_records
    }
    all_snapshots = list(snapshots_by_id.values())
    records_by_id: dict[uuid.UUID, Record] = {rec.id: rec for rec in all_records}
    target_ids = {rec.id for rec in all_records if rec.source_file_id == source_file.id}

    # 1. Single-record validation for this file's extracted records
    local_findings_by_id: dict[uuid.UUID, list[ValidationFinding]] = {}
    for rec in all_records:
        if rec.id in target_ids:
            snap = snapshots_by_id[rec.id]
            raw_nums = (bad_numeric_by_record or {}).get(rec.id)
            local = validate_record(
                snap,
                today=today,
                tolerance=tolerance,
                raw_numeric_values=raw_nums,
            )
            extras = list((extra_issues_by_record or {}).get(rec.id, ()))
            local_findings_by_id[rec.id] = extras + local
        else:
            # Preserve existing single-record & worker findings on untouched records
            local_findings_by_id[rec.id] = _orm_issues_to_findings(
                rec.validation_issues,
                exclude_codes=RELATIONAL_ISSUE_CODES,
            )

    # 2. Cross-check all extracted records (PDF-to-PDF and PDF-to-spreadsheet)
    report = crosscheck_records(all_snapshots, tolerance=tolerance)
    cc_issues_by_id = crosscheck_findings_to_issues(report, snapshots_by_id)

    # Replace CrossCheck rows cleanly so re-runs and late-arriving counterparts stay consistent
    session.execute(delete(CrossCheck))
    for finding in (*report.pdf_to_pdf, *report.pdf_to_excel):
        session.add(
            CrossCheck(
                source_record_id=finding.source_record_id,
                target_record_id=finding.target_record_id,
                check_kind=finding.check_kind,
                match_tier=finding.match_tier,
                match_confidence=finding.match_confidence,
                outcome=finding.outcome,
                diff_json=finding.diff,
            )
        )

    # 3. Duplicate + likely duplicate detection and issue sync across all affected records
    file_error_count = 0
    file_warning_count = 0
    file_needs_review_count = 0

    for rec_id, rec in records_by_id.items():
        snap = snapshots_by_id[rec_id]
        dup_findings = check_duplicate_invoices(snap, all_snapshots)
        likely_findings = check_likely_duplicates(snap, all_snapshots, tolerance=tolerance)
        cc_findings = cc_issues_by_id.get(rec_id, [])
        combined = local_findings_by_id[rec_id] + dup_findings + likely_findings + cc_findings

        if rec_id in target_ids:
            _persist_issues_for_record(session, rec, combined)
            file_error_count += sum(1 for f in combined if f.severity == "error")
            file_warning_count += sum(1 for f in combined if f.severity == "warning")
            if rec.needs_review:
                file_needs_review_count += 1
        else:
            # Refresh relational issues on existing records if they changed
            existing_rel = [
                (i.code, i.severity, i.field_name, i.message, i.related_record_id)
                for i in rec.validation_issues
                if i.code in RELATIONAL_ISSUE_CODES
            ]
            new_rel = [
                (f.code, f.severity, f.field, f.message, f.related_record_id)
                for f in (dup_findings + likely_findings + cc_findings)
            ]
            if sorted(existing_rel, key=str) != sorted(new_rel, key=str):
                _persist_issues_for_record(session, rec, combined)

    metrics = {
        "validated_records": len(target_ids),
        "errors": file_error_count,
        "warnings": file_warning_count,
        "needs_review_records": file_needs_review_count,
        "pdf_to_pdf_pairs": len(report.pdf_to_pdf),
        "pdf_to_excel_pairs": len(report.pdf_to_excel),
        "pdf_to_excel_discrepancies": sum(
            1 for f in report.pdf_to_excel if f.outcome == "discrepancy"
        ),
        "unmatched_docs": len(report.unmatched_doc_ids),
        "unmatched_sheets": len(report.unmatched_sheet_ids),
    }

    log_processing_event(
        session,
        source_file_id=source_file.id,
        job_id=job_id,
        event_type="validation_completed",
        level="warning" if file_error_count > 0 else "info",
        stage="validate",
        message=(
            f"Validated {len(target_ids)} record(s): {file_error_count} error(s), "
            f"{file_warning_count} warning(s), {file_needs_review_count} requiring review."
        ),
        details={
            "validated_records": len(target_ids),
            "errors": file_error_count,
            "warnings": file_warning_count,
            "needs_review_records": file_needs_review_count,
        },
    )
    log_processing_event(
        session,
        source_file_id=source_file.id,
        job_id=job_id,
        event_type="crosscheck_completed",
        level="warning" if metrics["pdf_to_excel_discrepancies"] > 0 else "info",
        stage="crosscheck",
        message=(
            f"Cross-check completed: {len(report.pdf_to_pdf)} PDF-to-PDF pair(s), "
            f"{len(report.pdf_to_excel)} PDF-to-spreadsheet pair(s) "
            f"({metrics['pdf_to_excel_discrepancies']} discrepancy), "
            f"{len(report.unmatched_doc_ids)} unmatched doc(s), "
            f"{len(report.unmatched_sheet_ids)} unmatched spreadsheet row(s)."
        ),
        details=metrics,
    )
    session.flush()
    return metrics


def revalidate_and_crosscheck_record(
    session: Session,
    record: Record,
    *,
    today: date | None = None,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> dict[str, Any]:
    """Re-run single-record validation, duplicate detection, and cross-checking after manual edit.

    Preserves worker-level warnings (e.g. SEGMENT_OVERSIZED), recomputes all single-record
    rules for `record`, and refreshes CrossCheck + relational issues across all records so
    both `record` and any affected counterparts reflect the correction immediately.
    """
    all_records = session.scalars(
        select(Record)
        .where(Record.extraction_status == "extracted")
        .options(
            selectinload(Record.line_items),
            selectinload(Record.source_file),
            selectinload(Record.validation_issues),
        )
        .execution_options(populate_existing=True)
    ).all()

    snapshots_by_id: dict[uuid.UUID, RecordSnapshot] = {
        rec.id: RecordSnapshot.from_orm(rec) for rec in all_records
    }
    all_snapshots = list(snapshots_by_id.values())
    records_by_id: dict[uuid.UUID, Record] = {rec.id: rec for rec in all_records}

    local_findings_by_id: dict[uuid.UUID, list[ValidationFinding]] = {}
    for rec in all_records:
        if rec.id == record.id:
            snap = snapshots_by_id[rec.id]
            # Preserve non-blocking worker findings (except LOW_OCR_CONFIDENCE once user verified)
            preserved = _orm_issues_to_findings(
                rec.validation_issues,
                exclude_codes=frozenset(
                    set(RELATIONAL_ISSUE_CODES)
                    | {
                        "MISSING_REQUIRED_FIELD",
                        "BAD_NUMBER",
                        "INVALID_NUMBER",
                        "LINE_ITEM_MATH_MISMATCH",
                        "LINE_SUM_MISMATCH",
                        "SUBTOTAL_MATH_MISMATCH",
                        "TOTAL_MATH_MISMATCH",
                        "IMPOSSIBLE_DATE",
                        "INVALID_DATE",
                        "FUTURE_DATE",
                        "VALUE_NOT_IN_SOURCE",
                        "LOW_OCR_CONFIDENCE",
                    }
                ),
            )
            local = validate_record(snap, today=today, tolerance=tolerance)
            # When a user manually corrects a record, VALUE_NOT_IN_SOURCE should not block
            # their explicit correction if they fixed a misread OCR/PDF value.
            filtered_local = [f for f in local if f.code != "VALUE_NOT_IN_SOURCE"]
            local_findings_by_id[rec.id] = preserved + filtered_local
        else:
            local_findings_by_id[rec.id] = _orm_issues_to_findings(
                rec.validation_issues,
                exclude_codes=RELATIONAL_ISSUE_CODES,
            )

    report = crosscheck_records(all_snapshots, tolerance=tolerance)
    cc_issues_by_id = crosscheck_findings_to_issues(report, snapshots_by_id)

    session.execute(delete(CrossCheck))
    for finding in (*report.pdf_to_pdf, *report.pdf_to_excel):
        session.add(
            CrossCheck(
                source_record_id=finding.source_record_id,
                target_record_id=finding.target_record_id,
                check_kind=finding.check_kind,
                match_tier=finding.match_tier,
                match_confidence=finding.match_confidence,
                outcome=finding.outcome,
                diff_json=finding.diff,
            )
        )

    target_errors = 0
    target_warnings = 0
    for rec_id, rec in records_by_id.items():
        snap = snapshots_by_id[rec_id]
        dup_findings = check_duplicate_invoices(snap, all_snapshots)
        likely_findings = check_likely_duplicates(snap, all_snapshots, tolerance=tolerance)
        cc_findings = cc_issues_by_id.get(rec_id, [])
        combined = local_findings_by_id[rec_id] + dup_findings + likely_findings + cc_findings

        if rec_id == record.id:
            _persist_issues_for_record(session, rec, combined)
            target_errors = sum(1 for f in combined if f.severity == "error")
            target_warnings = sum(1 for f in combined if f.severity == "warning")
        else:
            existing_rel = [
                (i.code, i.severity, i.field_name, i.message, i.related_record_id)
                for i in rec.validation_issues
                if i.code in RELATIONAL_ISSUE_CODES
            ]
            new_rel = [
                (f.code, f.severity, f.field, f.message, f.related_record_id)
                for f in (dup_findings + likely_findings + cc_findings)
            ]
            if sorted(existing_rel, key=str) != sorted(new_rel, key=str):
                _persist_issues_for_record(session, rec, combined)

    metrics = {
        "errors": target_errors,
        "warnings": target_warnings,
        "needs_review": record.needs_review,
        "pdf_to_pdf_pairs": len(report.pdf_to_pdf),
        "pdf_to_excel_pairs": len(report.pdf_to_excel),
    }
    session.flush()
    return metrics
