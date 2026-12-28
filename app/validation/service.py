"""Database orchestration for validation, duplicates, cross-checking, and processing events."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any, TypeVar

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import CrossCheck, ProcessingEvent, Record, SourceFile, ValidationIssue
from app.validation.crosscheck import (
    crosscheck_findings_to_issues,
    crosscheck_pdf_to_pdf,
    crosscheck_pdf_to_spreadsheets,
)
from app.validation.duplicates import (
    DOC_SOURCE_KINDS,
    check_duplicate_invoices,
    check_likely_duplicates,
    numeric_core,
    supplier_compatible,
)
from app.validation.rules import DEFAULT_MATH_TOLERANCE, determine_needs_review, validate_record
from app.validation.types import (
    CrossCheckFinding,
    CrossCheckReport,
    RecordSnapshot,
    ValidationFinding,
)

T = TypeVar("T")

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

_SINGLE_RECORD_RECOMPUTED_CODES: frozenset[str] = frozenset(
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
)

_MAX_NUMERIC_INV_WIDTH = 24
_IN_CHUNK_SIZE = 200
_CLAUSE_CHUNK_SIZE = 50


def _chunked(items: Sequence[T], size: int) -> list[Sequence[T]]:
    if not items:
        return []
    return [items[i : i + size] for i in range(0, len(items), size)]


def _record_load_options():
    return (
        selectinload(Record.line_items),
        selectinload(Record.source_file),
        selectinload(Record.validation_issues),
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


def _preserve_untouched_issues(
    issues: Sequence[ValidationIssue],
    replaced_target_ids: set[uuid.UUID],
) -> list[ValidationFinding]:
    """Keep local/worker issues and relational issues pointing to untouched third records."""
    preserved: list[ValidationFinding] = []
    for issue in issues:
        if issue.code == "UNMATCHED_RECORD":
            continue
        if issue.code in RELATIONAL_ISSUE_CODES and (
            issue.related_record_id is None or issue.related_record_id in replaced_target_ids
        ):
            continue
        sev = "error" if issue.severity == "error" else "warning"
        preserved.append(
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
    return preserved


def _make_unmatched_sheet_finding(sheet: RecordSnapshot) -> ValidationFinding:
    inv = sheet.invoice_number
    return ValidationFinding(
        code="UNMATCHED_RECORD",
        severity="warning",
        field="invoice_number",
        message=(
            f"No matching PDF or image invoice found for spreadsheet invoice '{inv}'."
            if inv
            else "No matching PDF or image invoice found for this spreadsheet row."
        ),
        actual_value=inv,
    )


def _expand_invoice_number_keys(norm_inv: str | None) -> list[str]:
    """Return exact normalized invoice number keys (including zero-padded variants for numeric IDs)."""
    if not norm_inv:
        return []
    core = numeric_core(norm_inv)
    if core is None:
        return [norm_inv]
    max_width = max(len(norm_inv), _MAX_NUMERIC_INV_WIDTH)
    seen: set[str] = {norm_inv}
    keys: list[str] = [norm_inv]
    for width in range(len(core), max_width + 1):
        padded = core.zfill(width)
        if padded not in seen:
            seen.add(padded)
            keys.append(padded)
    return keys


def _find_previously_linked_record_ids(
    session: Session,
    target_records: Sequence[Record],
    replaced_target_ids: set[uuid.UUID],
) -> set[uuid.UUID]:
    """Return IDs of records currently linked to `replaced_target_ids` via CrossCheck or ValidationIssue."""
    if not replaced_target_ids:
        return set()

    linked: set[uuid.UUID] = {
        issue.related_record_id
        for rec in target_records
        for issue in rec.validation_issues
        if issue.related_record_id is not None
    }

    for id_chunk in _chunked(list(replaced_target_ids), _IN_CHUNK_SIZE):
        cc_pairs = session.execute(
            select(CrossCheck.source_record_id, CrossCheck.target_record_id).where(
                or_(
                    CrossCheck.source_record_id.in_(id_chunk),
                    CrossCheck.target_record_id.in_(id_chunk),
                )
            )
        ).all()
        for src_id, tgt_id in cc_pairs:
            linked.add(src_id)
            linked.add(tgt_id)

        incoming_issue_record_ids = session.scalars(
            select(ValidationIssue.record_id).where(
                ValidationIssue.related_record_id.in_(id_chunk)
            )
        ).all()
        linked.update(incoming_issue_record_ids)

    linked.difference_update(replaced_target_ids)
    return linked


def _query_candidate_record_ids(
    session: Session,
    target_snapshots: Sequence[RecordSnapshot],
    exclude_ids: set[uuid.UUID],
    *,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> set[uuid.UUID]:
    """Query candidate record IDs using indexed invoice_number, supplier, date, and total."""
    candidate_ids: set[uuid.UUID] = set()
    if not target_snapshots:
        return candidate_ids

    inv_keys: set[str] = set()
    exact_triples: set[tuple[str, date, Decimal]] = set()
    suppliers_by_date_total: dict[tuple[date, Decimal], set[str]] = defaultdict(set)

    for snap in target_snapshots:
        for key in _expand_invoice_number_keys(snap.norm_invoice_number):
            inv_keys.add(key)
        if (
            snap.norm_supplier_name
            and snap.invoice_date is not None
            and snap.total is not None
            and snap.total.is_finite()
        ):
            exact_triples.add((snap.norm_supplier_name, snap.invoice_date, snap.total))
            suppliers_by_date_total[(snap.invoice_date, snap.total)].add(snap.norm_supplier_name)

    # 1. Indexed norm_invoice_number lookup (ix_records_norm_inv_num)
    for inv_chunk in _chunked(sorted(inv_keys), _IN_CHUNK_SIZE):
        inv_matches = session.scalars(
            select(Record.id).where(
                Record.extraction_status == "extracted",
                Record.norm_invoice_number.is_not(None),
                Record.norm_invoice_number.in_(inv_chunk),
            )
        ).all()
        candidate_ids.update(inv_matches)

    # 2. Indexed (norm_supplier_name, invoice_date, total) lookup (ix_records_supplier_date_total)
    for triple_chunk in _chunked(sorted(exact_triples), _CLAUSE_CHUNK_SIZE):
        triple_clauses = [
            and_(
                Record.norm_supplier_name == sup,
                Record.invoice_date == inv_date,
                Record.total.between(tot - tolerance, tot + tolerance),
            )
            for sup, inv_date, tot in triple_chunk
        ]
        exact_matches = session.scalars(
            select(Record.id).where(
                Record.extraction_status == "extracted",
                or_(*triple_clauses),
            )
        ).all()
        candidate_ids.update(exact_matches)

    # 3. Indexed (invoice_date, total) projection filtered by supplier_compatible for fuzzy supplier names
    dt_tot_keys = sorted(suppliers_by_date_total.keys())
    for dt_chunk in _chunked(dt_tot_keys, _CLAUSE_CHUNK_SIZE):
        dt_clauses = [
            and_(
                Record.invoice_date == inv_date,
                Record.total.between(tot - tolerance, tot + tolerance),
            )
            for inv_date, tot in dt_chunk
        ]
        fuzzy_rows = session.execute(
            select(
                Record.id,
                Record.norm_supplier_name,
                Record.invoice_date,
                Record.total,
            ).where(
                Record.extraction_status == "extracted",
                Record.norm_supplier_name.is_not(None),
                or_(*dt_clauses),
            )
        ).all()
        for rid, cand_sup, cand_date, cand_tot in fuzzy_rows:
            if rid in candidate_ids or rid in exclude_ids or not cand_sup:
                continue
            for inv_date, tot in dt_chunk:
                if (
                    cand_date == inv_date
                    and cand_tot is not None
                    and abs(cand_tot - tot) <= tolerance
                    and any(
                        supplier_compatible(target_sup, cand_sup)
                        for target_sup in suppliers_by_date_total[(inv_date, tot)]
                    )
                ):
                    candidate_ids.add(rid)
                    break

    candidate_ids.difference_update(exclude_ids)
    return candidate_ids


def _load_records_by_ids(session: Session, record_ids: set[uuid.UUID]) -> list[Record]:
    if not record_ids:
        return []
    loaded: list[Record] = []
    for id_chunk in _chunked(list(record_ids), _IN_CHUNK_SIZE):
        rows = session.scalars(
            select(Record)
            .where(
                Record.id.in_(id_chunk),
                Record.extraction_status == "extracted",
            )
            .options(*_record_load_options())
            .execution_options(populate_existing=True)
        ).all()
        loaded.extend(rows)
    return loaded


def _issues_changed(rec: Record, combined: Sequence[ValidationFinding]) -> bool:
    existing_sig = sorted(
        (
            i.code,
            i.severity,
            i.field_name or "",
            i.message,
            i.expected_value or "",
            i.actual_value or "",
            str(i.related_record_id) if i.related_record_id else "",
        )
        for i in rec.validation_issues
    )
    new_sig = sorted(
        (
            f.code,
            f.severity,
            f.field or "",
            f.message,
            f.expected_value or "",
            f.actual_value or "",
            str(f.related_record_id) if f.related_record_id else "",
        )
        for f in combined
    )
    if existing_sig != new_sig:
        return True
    expected_review = determine_needs_review(combined, rec.uncertain_fields or ())
    expected_status = "needs_review" if expected_review else "valid"
    return rec.needs_review != expected_review or rec.validation_status != expected_status


def _sync_crosschecks_and_relational_issues(
    session: Session,
    *,
    replaced_target_ids: set[uuid.UUID],
    extracted_targets: Sequence[Record],
    target_snapshots_by_id: Mapping[uuid.UUID, RecordSnapshot],
    extra_records: Sequence[Record],
    local_findings_by_target: Mapping[uuid.UUID, Sequence[ValidationFinding]],
    tolerance: Decimal,
) -> tuple[list[CrossCheckFinding], list[CrossCheckFinding], set[uuid.UUID], int, int, int]:
    """Replace affected CrossCheck rows and update relational ValidationIssues on affected records."""
    snapshots_by_id: dict[uuid.UUID, RecordSnapshot] = dict(target_snapshots_by_id)
    for rec in extra_records:
        snapshots_by_id[rec.id] = RecordSnapshot.from_orm(rec)

    target_snapshots = [snapshots_by_id[rec.id] for rec in extracted_targets]
    active_snapshots = list(snapshots_by_id.values())
    doc_snapshots = [s for s in active_snapshots if s.source_kind in DOC_SOURCE_KINDS]
    sheet_snapshots = [s for s in active_snapshots if s.source_kind == "spreadsheet"]

    pdf_to_pdf = [
        f
        for f in crosscheck_pdf_to_pdf(doc_snapshots, tolerance=tolerance)
        if f.source_record_id in replaced_target_ids or f.target_record_id in replaced_target_ids
    ]
    if doc_snapshots and sheet_snapshots:
        pdf_to_excel_all, _, _ = crosscheck_pdf_to_spreadsheets(
            doc_snapshots,
            sheet_snapshots,
            tolerance=tolerance,
        )
        pdf_to_excel = [
            f
            for f in pdf_to_excel_all
            if f.source_record_id in replaced_target_ids or f.target_record_id in replaced_target_ids
        ]
    else:
        pdf_to_excel = []

    # Delete and replace ONLY CrossCheck rows belonging to replaced_target_ids
    for id_chunk in _chunked(list(replaced_target_ids), _IN_CHUNK_SIZE):
        session.execute(
            delete(CrossCheck).where(
                or_(
                    CrossCheck.source_record_id.in_(id_chunk),
                    CrossCheck.target_record_id.in_(id_chunk),
                )
            )
        )
    for finding in (*pdf_to_pdf, *pdf_to_excel):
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
    session.flush()

    # Check which affected spreadsheet records currently have >=1 pdf_to_excel CrossCheck in DB
    affected_sheet_ids = [
        rid for rid, snap in snapshots_by_id.items() if snap.source_kind == "spreadsheet"
    ]
    matched_sheet_ids: set[uuid.UUID] = set()
    for id_chunk in _chunked(affected_sheet_ids, _IN_CHUNK_SIZE):
        rows = session.execute(
            select(CrossCheck.source_record_id, CrossCheck.target_record_id).where(
                CrossCheck.check_kind == "pdf_to_excel",
                or_(
                    CrossCheck.target_record_id.in_(id_chunk),
                    CrossCheck.source_record_id.in_(id_chunk),
                ),
            )
        ).all()
        for src_id, tgt_id in rows:
            matched_sheet_ids.add(src_id)
            matched_sheet_ids.add(tgt_id)

    discrepancy_report = CrossCheckReport(
        pdf_to_pdf=tuple(pdf_to_pdf),
        pdf_to_excel=tuple(pdf_to_excel),
    )
    cc_issues_by_id = crosscheck_findings_to_issues(discrepancy_report, snapshots_by_id)

    target_error_count = 0
    target_warning_count = 0
    target_needs_review_count = 0

    # 1. Persist full findings for target records
    for rec in extracted_targets:
        snap = snapshots_by_id[rec.id]
        dup_findings = check_duplicate_invoices(snap, active_snapshots)
        likely_findings = check_likely_duplicates(snap, active_snapshots, tolerance=tolerance)
        cc_findings = list(cc_issues_by_id.get(rec.id, ()))
        if snap.source_kind == "spreadsheet" and rec.id not in matched_sheet_ids:
            cc_findings.append(_make_unmatched_sheet_finding(snap))

        combined = (
            list(local_findings_by_target.get(rec.id, ()))
            + dup_findings
            + likely_findings
            + cc_findings
        )
        _persist_issues_for_record(session, rec, combined)
        target_error_count += sum(1 for f in combined if f.severity == "error")
        target_warning_count += sum(1 for f in combined if f.severity == "warning")
        if rec.needs_review:
            target_needs_review_count += 1

    # 2. Incrementally update relational findings on candidate / previously-linked counterparts
    for rec in extra_records:
        snap = snapshots_by_id[rec.id]
        preserved = _preserve_untouched_issues(rec.validation_issues, replaced_target_ids)
        dup_vs_targets = check_duplicate_invoices(snap, target_snapshots)
        likely_vs_targets = check_likely_duplicates(
            snap, target_snapshots, tolerance=tolerance
        )
        cc_vs_targets = list(cc_issues_by_id.get(rec.id, ()))
        if snap.source_kind == "spreadsheet" and rec.id not in matched_sheet_ids:
            cc_vs_targets.append(_make_unmatched_sheet_finding(snap))

        combined = preserved + dup_vs_targets + likely_vs_targets + cc_vs_targets
        if _issues_changed(rec, combined):
            _persist_issues_for_record(session, rec, combined)

    return (
        pdf_to_pdf,
        pdf_to_excel,
        matched_sheet_ids,
        target_error_count,
        target_warning_count,
        target_needs_review_count,
    )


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
    """Run single-record validation, duplicate detection, and cross-checking using candidate queries.

    Queries only candidate/linked counterpart records by indexed supplier, invoice number, date,
    and total, and replaces only CrossCheck rows involving this file's records.
    """
    file_records = list(
        session.scalars(
            select(Record)
            .where(Record.source_file_id == source_file.id)
            .options(*_record_load_options())
            .execution_options(populate_existing=True)
        ).all()
    )
    replaced_target_ids = {rec.id for rec in file_records}
    extracted_targets = [rec for rec in file_records if rec.extraction_status == "extracted"]

    target_snapshots_by_id: dict[uuid.UUID, RecordSnapshot] = {
        rec.id: RecordSnapshot.from_orm(rec, original_filename=source_file.original_filename)
        for rec in extracted_targets
    }
    target_snapshots = list(target_snapshots_by_id.values())

    prev_linked_ids = _find_previously_linked_record_ids(
        session, file_records, replaced_target_ids
    )
    candidate_ids = _query_candidate_record_ids(
        session,
        target_snapshots,
        replaced_target_ids,
        tolerance=tolerance,
    )
    extra_records = _load_records_by_ids(session, prev_linked_ids | candidate_ids)

    # 1. Single-record validation for this file's extracted records
    local_findings_by_target: dict[uuid.UUID, list[ValidationFinding]] = {}
    for rec in extracted_targets:
        snap = target_snapshots_by_id[rec.id]
        raw_nums = (bad_numeric_by_record or {}).get(rec.id)
        local = validate_record(
            snap,
            today=today,
            tolerance=tolerance,
            raw_numeric_values=raw_nums,
        )
        extras = list((extra_issues_by_record or {}).get(rec.id, ()))
        local_findings_by_target[rec.id] = extras + local

    # 2. Scoped cross-check & duplicate sync across affected records only
    (
        pdf_to_pdf,
        pdf_to_excel,
        matched_sheet_ids,
        file_error_count,
        file_warning_count,
        file_needs_review_count,
    ) = _sync_crosschecks_and_relational_issues(
        session,
        replaced_target_ids=replaced_target_ids,
        extracted_targets=extracted_targets,
        target_snapshots_by_id=target_snapshots_by_id,
        extra_records=extra_records,
        local_findings_by_target=local_findings_by_target,
        tolerance=tolerance,
    )

    unmatched_sheets = sum(
        1
        for rec in extracted_targets
        if target_snapshots_by_id[rec.id].source_kind == "spreadsheet"
        and rec.id not in matched_sheet_ids
    )

    metrics = {
        "validated_records": len(extracted_targets),
        "errors": file_error_count,
        "warnings": file_warning_count,
        "needs_review_records": file_needs_review_count,
        "pdf_to_pdf_pairs": len(pdf_to_pdf),
        "pdf_to_excel_pairs": len(pdf_to_excel),
        "pdf_to_excel_discrepancies": sum(
            1 for f in pdf_to_excel if f.outcome == "discrepancy"
        ),
        "unmatched_docs": 0,
        "unmatched_sheets": unmatched_sheets,
    }

    log_processing_event(
        session,
        source_file_id=source_file.id,
        job_id=job_id,
        event_type="validation_completed",
        level="warning" if file_error_count > 0 else "info",
        stage="validate",
        message=(
            f"Validated {len(extracted_targets)} record(s): {file_error_count} error(s), "
            f"{file_warning_count} warning(s), {file_needs_review_count} requiring review."
        ),
        details={
            "validated_records": len(extracted_targets),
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
            f"Cross-check completed: {len(pdf_to_pdf)} PDF-to-PDF pair(s), "
            f"{len(pdf_to_excel)} PDF-to-spreadsheet pair(s) "
            f"({metrics['pdf_to_excel_discrepancies']} discrepancy), "
            f"0 unmatched doc(s), "
            f"{unmatched_sheets} unmatched spreadsheet row(s)."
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

    Queries only candidate/linked counterpart records and replaces only CrossCheck rows
    involving `record`, so both `record` and any affected counterparts reflect the edit immediately.
    """
    refreshed = session.scalar(
        select(Record)
        .where(Record.id == record.id)
        .options(*_record_load_options())
        .execution_options(populate_existing=True)
    )
    target = refreshed if refreshed is not None else record
    replaced_target_ids = {target.id}

    extracted_targets = [target] if target.extraction_status == "extracted" else []
    target_snapshots_by_id: dict[uuid.UUID, RecordSnapshot] = {
        rec.id: RecordSnapshot.from_orm(rec) for rec in extracted_targets
    }
    target_snapshots = list(target_snapshots_by_id.values())

    prev_linked_ids = _find_previously_linked_record_ids(
        session, [target], replaced_target_ids
    )
    candidate_ids = _query_candidate_record_ids(
        session,
        target_snapshots,
        replaced_target_ids,
        tolerance=tolerance,
    )
    extra_records = _load_records_by_ids(session, prev_linked_ids | candidate_ids)

    local_findings_by_target: dict[uuid.UUID, list[ValidationFinding]] = {}
    for rec in extracted_targets:
        snap = target_snapshots_by_id[rec.id]
        preserved = _orm_issues_to_findings(
            rec.validation_issues,
            exclude_codes=_SINGLE_RECORD_RECOMPUTED_CODES,
        )
        local = validate_record(snap, today=today, tolerance=tolerance)
        # Manual user edits fixing an OCR/PDF value are not blocked by VALUE_NOT_IN_SOURCE.
        filtered_local = [f for f in local if f.code != "VALUE_NOT_IN_SOURCE"]
        local_findings_by_target[rec.id] = preserved + filtered_local

    (
        pdf_to_pdf,
        pdf_to_excel,
        _matched_sheet_ids,
        target_errors,
        target_warnings,
        _target_review_count,
    ) = _sync_crosschecks_and_relational_issues(
        session,
        replaced_target_ids=replaced_target_ids,
        extracted_targets=extracted_targets,
        target_snapshots_by_id=target_snapshots_by_id,
        extra_records=extra_records,
        local_findings_by_target=local_findings_by_target,
        tolerance=tolerance,
    )

    metrics = {
        "errors": target_errors,
        "warnings": target_warnings,
        "needs_review": target.needs_review,
        "pdf_to_pdf_pairs": len(pdf_to_pdf),
        "pdf_to_excel_pairs": len(pdf_to_excel),
    }
    session.flush()
    return metrics
