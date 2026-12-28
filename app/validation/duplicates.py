"""Pure duplicate and likely-duplicate invoice detection functions."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from difflib import SequenceMatcher

from app.schemas import format_money
from app.validation.rules import DEFAULT_MATH_TOLERANCE
from app.validation.types import RecordSnapshot, ValidationFinding

DOC_SOURCE_KINDS: frozenset[str] = frozenset({"pdf", "image"})


def same_source_group(a: RecordSnapshot, b: RecordSnapshot) -> bool:
    """True when both records belong to the document pool (pdf/image) or both to spreadsheet."""
    return (a.source_kind in DOC_SOURCE_KINDS) == (b.source_kind in DOC_SOURCE_KINDS)


def numeric_core(norm_invoice_number: str | None) -> str | None:
    """Strip leading zeroes on purely numeric invoice numbers ('00042' -> '42')."""
    if not norm_invoice_number or not norm_invoice_number.isdigit():
        return None
    stripped = norm_invoice_number.lstrip("0")
    return stripped or "0"


def invoice_numbers_match(norm_a: str | None, norm_b: str | None) -> bool:
    """True if two normalized invoice numbers match exactly or via leading-zero numeric core."""
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    core_a = numeric_core(norm_a)
    core_b = numeric_core(norm_b)
    return core_a is not None and core_b is not None and core_a == core_b


def supplier_compatible(norm_a: str | None, norm_b: str | None) -> bool:
    """True if normalized supplier names match, contain each other (>=4 chars), or score >= 0.82."""
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    if len(norm_a) >= 4 and len(norm_b) >= 4 and (norm_a in norm_b or norm_b in norm_a):
        return True
    return SequenceMatcher(None, norm_a, norm_b).ratio() >= 0.82


def _is_exact_duplicate_pair(record: RecordSnapshot, candidate: RecordSnapshot) -> bool:
    if record.id is not None and candidate.id is not None and record.id == candidate.id:
        return False
    if not same_source_group(record, candidate):
        return False
    return invoice_numbers_match(
        record.norm_invoice_number,
        candidate.norm_invoice_number,
    ) and supplier_compatible(record.norm_supplier_name, candidate.norm_supplier_name)


def check_duplicate_invoices(
    record: RecordSnapshot,
    candidates: Sequence[RecordSnapshot],
) -> list[ValidationFinding]:
    """Detect duplicate invoices by normalized supplier + invoice number within the same source group."""
    if not record.norm_invoice_number or not record.norm_supplier_name:
        return []

    findings: list[ValidationFinding] = []
    for cand in candidates:
        if not _is_exact_duplicate_pair(record, cand):
            continue
        findings.append(
            ValidationFinding(
                code="DUPLICATE_INVOICE",
                severity="error",
                field="invoice_number",
                message=(
                    f"Duplicate invoice '{record.invoice_number}' from '{record.supplier_name}' "
                    f"matches {cand.display_label()}."
                ),
                actual_value=record.invoice_number,
                related_record_id=cand.id,
            )
        )
    return findings


def check_likely_duplicates(
    record: RecordSnapshot,
    candidates: Sequence[RecordSnapshot],
    *,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> list[ValidationFinding]:
    """Detect likely duplicate invoices by normalized supplier + invoice date + total."""
    if (
        not record.norm_supplier_name
        or record.invoice_date is None
        or record.total is None
        or not record.total.is_finite()
    ):
        return []

    findings: list[ValidationFinding] = []
    for cand in candidates:
        if record.id is not None and cand.id is not None and record.id == cand.id:
            continue
        if not same_source_group(record, cand):
            continue
        if _is_exact_duplicate_pair(record, cand):
            # Already captured by check_duplicate_invoices.
            continue
        if not supplier_compatible(record.norm_supplier_name, cand.norm_supplier_name):
            continue
        if cand.invoice_date != record.invoice_date:
            continue
        if cand.total is None or not cand.total.is_finite():
            continue
        if abs(record.total - cand.total) > tolerance:
            continue
        if record.currency and cand.currency and record.currency != cand.currency:
            continue

        findings.append(
            ValidationFinding(
                code="LIKELY_DUPLICATE",
                severity="warning",
                field="total",
                message=(
                    f"Likely duplicate of {cand.display_label()}: same supplier "
                    f"('{record.supplier_name}'), date ({record.invoice_date.isoformat()}), "
                    f"and total ({format_money(record.total)})."
                ),
                actual_value=format_money(record.total),
                related_record_id=cand.id,
            )
        )
    return findings
