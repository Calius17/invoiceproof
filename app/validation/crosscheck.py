"""Pure PDF-to-PDF and PDF-to-spreadsheet cross-checking on normalized supplier & invoice number."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal

from app.schemas import format_money
from app.validation.duplicates import (
    DOC_SOURCE_KINDS,
    invoice_numbers_match,
    numeric_core,
    supplier_compatible,
)
from app.validation.rules import DEFAULT_MATH_TOLERANCE
from app.validation.types import (
    CrossCheckFinding,
    CrossCheckReport,
    RecordSnapshot,
    ValidationFinding,
)


def _invoice_bucket_keys(norm_inv: str | None) -> tuple[str, ...]:
    if not norm_inv:
        return ()
    core = numeric_core(norm_inv)
    if core is not None and core != norm_inv:
        return (norm_inv, f"num:{core}")
    if core is not None:
        return (norm_inv, f"num:{core}")
    return (norm_inv,)


def compare_records(
    source: RecordSnapshot,
    target: RecordSnapshot,
    *,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> dict[str, dict[str, str | None]]:
    """Compare populated financial and identity fields between two matched records."""
    diff: dict[str, dict[str, str | None]] = {}

    # Total is always compared if non-null on either side.
    if source.total is not None or target.total is not None:
        if source.total is None or target.total is None:
            diff["total"] = {
                "source": format_money(source.total),
                "target": format_money(target.total),
                "delta": None,
            }
        elif abs(source.total - target.total) > tolerance:
            diff["total"] = {
                "source": format_money(source.total),
                "target": format_money(target.total),
                "delta": format_money(source.total - target.total),
            }

    # Other money fields are compared when non-null on both sides.
    for field_name in ("subtotal", "tax", "discount", "shipping"):
        src_val: Decimal | None = getattr(source, field_name)
        tgt_val: Decimal | None = getattr(target, field_name)
        if src_val is not None and tgt_val is not None and abs(src_val - tgt_val) > tolerance:
            diff[field_name] = {
                "source": format_money(src_val),
                "target": format_money(tgt_val),
                "delta": format_money(src_val - tgt_val),
            }

    if source.currency and target.currency and source.currency != target.currency:
        diff["currency"] = {
            "source": source.currency,
            "target": target.currency,
        }

    if source.invoice_date and target.invoice_date and source.invoice_date != target.invoice_date:
        diff["invoice_date"] = {
            "source": source.invoice_date.isoformat(),
            "target": target.invoice_date.isoformat(),
        }

    if (
        source.norm_invoice_number
        and target.norm_invoice_number
        and not invoice_numbers_match(source.norm_invoice_number, target.norm_invoice_number)
    ):
        diff["invoice_number"] = {
            "source": source.invoice_number,
            "target": target.invoice_number,
        }

    return diff


def _match_pair_tier(
    a: RecordSnapshot,
    b: RecordSnapshot,
    *,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> tuple[str, Decimal] | None:
    """Return (match_tier, confidence) when two records match on supplier & invoice number."""
    if not invoice_numbers_match(a.norm_invoice_number, b.norm_invoice_number):
        return None

    if supplier_compatible(a.norm_supplier_name, b.norm_supplier_name):
        return ("exact_inv_supplier", Decimal("1.000"))

    # Tier 2 fallback: one side omitted supplier name, invoice number is specific (>=4 chars),
    # and total or date corroborates the match.
    if (
        (not a.norm_supplier_name or not b.norm_supplier_name)
        and a.norm_invoice_number
        and len(a.norm_invoice_number) >= 4
    ):
        same_total = (
            a.total is not None
            and b.total is not None
            and abs(a.total - b.total) <= tolerance
        )
        close_date = (
            a.invoice_date is not None
            and b.invoice_date is not None
            and abs((a.invoice_date - b.invoice_date).days) <= 3
        )
        if same_total or close_date:
            return ("exact_inv_only", Decimal("0.850"))

    return None


def crosscheck_pdf_to_pdf(
    doc_records: Sequence[RecordSnapshot],
    *,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> list[CrossCheckFinding]:
    """Cross-check PDF/image records against each other on normalized supplier and invoice number."""
    by_key: dict[str, list[RecordSnapshot]] = defaultdict(list)
    for rec in doc_records:
        if rec.id is None:
            continue
        for key in _invoice_bucket_keys(rec.norm_invoice_number):
            by_key[key].append(rec)

    seen_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
    findings: list[CrossCheckFinding] = []

    for bucket in by_key.values():
        if len(bucket) < 2:
            continue
        for i in range(len(bucket)):
            for j in range(i + 1, len(bucket)):
                rec_a, rec_b = bucket[i], bucket[j]
                assert rec_a.id is not None and rec_b.id is not None
                if rec_a.id == rec_b.id:
                    continue
                first, second = (rec_a, rec_b) if rec_a.id < rec_b.id else (rec_b, rec_a)
                pair = (first.id, second.id)
                if pair in seen_pairs:
                    continue

                tier = _match_pair_tier(first, second, tolerance=tolerance)
                if tier is None:
                    continue
                seen_pairs.add(pair)

                diff = compare_records(first, second, tolerance=tolerance)
                outcome = "discrepancy" if diff else "duplicate"
                findings.append(
                    CrossCheckFinding(
                        source_record_id=first.id,
                        target_record_id=second.id,
                        check_kind="pdf_to_pdf",
                        match_tier=tier[0],
                        match_confidence=tier[1],
                        outcome=outcome,
                        diff=diff,
                    )
                )

    findings.sort(key=lambda f: (str(f.source_record_id), str(f.target_record_id)))
    return findings


def crosscheck_pdf_to_spreadsheets(
    doc_records: Sequence[RecordSnapshot],
    sheet_records: Sequence[RecordSnapshot],
    *,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> tuple[list[CrossCheckFinding], list[uuid.UUID], list[uuid.UUID]]:
    """Cross-check PDF/image records against spreadsheet rows on normalized supplier & invoice number.

    Returns (findings, unmatched_doc_ids, unmatched_sheet_ids).
    """
    sheets_by_key: dict[str, list[RecordSnapshot]] = defaultdict(list)
    for sheet in sheet_records:
        if sheet.id is None:
            continue
        for key in _invoice_bucket_keys(sheet.norm_invoice_number):
            sheets_by_key[key].append(sheet)

    seen_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
    matched_doc_ids: set[uuid.UUID] = set()
    matched_sheet_ids: set[uuid.UUID] = set()
    findings: list[CrossCheckFinding] = []

    for doc in doc_records:
        if doc.id is None:
            continue
        candidate_sheets: list[RecordSnapshot] = []
        seen_sheet_ids: set[uuid.UUID] = set()
        for key in _invoice_bucket_keys(doc.norm_invoice_number):
            for sheet in sheets_by_key.get(key, ()):
                assert sheet.id is not None
                if sheet.id not in seen_sheet_ids:
                    seen_sheet_ids.add(sheet.id)
                    candidate_sheets.append(sheet)

        for sheet in candidate_sheets:
            assert sheet.id is not None
            pair = (doc.id, sheet.id)
            if pair in seen_pairs:
                continue
            tier = _match_pair_tier(doc, sheet, tolerance=tolerance)
            if tier is None:
                continue
            seen_pairs.add(pair)
            matched_doc_ids.add(doc.id)
            matched_sheet_ids.add(sheet.id)

            diff = compare_records(doc, sheet, tolerance=tolerance)
            outcome = "discrepancy" if diff else "matched"
            findings.append(
                CrossCheckFinding(
                    source_record_id=doc.id,
                    target_record_id=sheet.id,
                    check_kind="pdf_to_excel",
                    match_tier=tier[0],
                    match_confidence=tier[1],
                    outcome=outcome,
                    diff=diff,
                )
            )

    unmatched_doc_ids = [
        doc.id for doc in doc_records if doc.id is not None and doc.id not in matched_doc_ids
    ]
    unmatched_sheet_ids = [
        sheet.id
        for sheet in sheet_records
        if sheet.id is not None and sheet.id not in matched_sheet_ids
    ]
    findings.sort(key=lambda f: (str(f.source_record_id), str(f.target_record_id)))
    return findings, unmatched_doc_ids, unmatched_sheet_ids


def crosscheck_records(
    records: Sequence[RecordSnapshot],
    *,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> CrossCheckReport:
    """Run both PDF-to-PDF and PDF-to-spreadsheet cross-checks across a record collection."""
    doc_records = [r for r in records if r.source_kind in DOC_SOURCE_KINDS]
    sheet_records = [r for r in records if r.source_kind == "spreadsheet"]

    pdf_to_pdf = crosscheck_pdf_to_pdf(doc_records, tolerance=tolerance)
    if doc_records and sheet_records:
        pdf_to_excel, unmatched_docs, unmatched_sheets = crosscheck_pdf_to_spreadsheets(
            doc_records,
            sheet_records,
            tolerance=tolerance,
        )
    else:
        pdf_to_excel, unmatched_docs, unmatched_sheets = [], [], []

    return CrossCheckReport(
        pdf_to_pdf=tuple(pdf_to_pdf),
        pdf_to_excel=tuple(pdf_to_excel),
        unmatched_doc_ids=tuple(unmatched_docs),
        unmatched_sheet_ids=tuple(unmatched_sheets),
    )


def crosscheck_findings_to_issues(
    report: CrossCheckReport,
    records_by_id: Mapping[uuid.UUID, RecordSnapshot],
) -> dict[uuid.UUID, list[ValidationFinding]]:
    """Convert cross-check discrepancies and unmatched records into per-record ValidationFindings."""
    issues_by_record: dict[uuid.UUID, list[ValidationFinding]] = defaultdict(list)

    for finding in (*report.pdf_to_pdf, *report.pdf_to_excel):
        if finding.outcome != "discrepancy":
            continue
        src = records_by_id.get(finding.source_record_id)
        tgt = records_by_id.get(finding.target_record_id)
        src_label = src.display_label() if src else str(finding.source_record_id)
        tgt_label = tgt.display_label() if tgt else str(finding.target_record_id)
        kind_label = "PDF" if finding.check_kind == "pdf_to_pdf" else "spreadsheet"

        for field_name, values in finding.diff.items():
            src_val = values.get("source")
            tgt_val = values.get("target")
            issues_by_record[finding.source_record_id].append(
                ValidationFinding(
                    code="CROSSCHECK_MISMATCH",
                    severity="error",
                    field=field_name,
                    message=(
                        f"Cross-check discrepancy against {kind_label} {tgt_label}: "
                        f"{field_name} is {src_val} vs {tgt_val}."
                    ),
                    expected_value=tgt_val,
                    actual_value=src_val,
                    related_record_id=finding.target_record_id,
                )
            )
            issues_by_record[finding.target_record_id].append(
                ValidationFinding(
                    code="CROSSCHECK_MISMATCH",
                    severity="error",
                    field=field_name,
                    message=(
                        f"Cross-check discrepancy against document {src_label}: "
                        f"{field_name} is {tgt_val} vs {src_val}."
                    ),
                    expected_value=src_val,
                    actual_value=tgt_val,
                    related_record_id=finding.source_record_id,
                )
            )

    for doc_id in report.unmatched_doc_ids:
        doc = records_by_id.get(doc_id)
        inv = doc.invoice_number if doc else None
        issues_by_record[doc_id].append(
            ValidationFinding(
                code="UNMATCHED_RECORD",
                severity="warning",
                field="invoice_number",
                message=(
                    f"No matching spreadsheet row found for document invoice '{inv}'."
                    if inv
                    else "No matching spreadsheet row found for this document."
                ),
                actual_value=inv,
            )
        )

    for sheet_id in report.unmatched_sheet_ids:
        sheet = records_by_id.get(sheet_id)
        inv = sheet.invoice_number if sheet else None
        issues_by_record[sheet_id].append(
            ValidationFinding(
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
        )

    return dict(issues_by_record)
