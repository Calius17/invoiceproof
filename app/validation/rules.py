"""Pure, table-testable Decimal and semantic validation rules for invoices and receipts."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.extraction.extractor import CORP_SUFFIX_RE, normalize_invoice_number, parse_decimal
from app.schemas import format_money, format_quantity
from app.validation.types import RecordSnapshot, ValidationFinding

DEFAULT_MATH_TOLERANCE = Decimal("0.02")

INVOICE_REQUIRED_FIELDS: tuple[str, ...] = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "currency",
    "total",
)
# Receipts do not require an invoice number or customer name.
RECEIPT_REQUIRED_FIELDS: tuple[str, ...] = (
    "invoice_date",
    "supplier_name",
    "currency",
    "total",
)

# Warnings severe enough to set needs_review=True (in addition to all severity=="error" findings).
SERIOUS_WARNING_CODES: frozenset[str] = frozenset(
    {
        "LIKELY_DUPLICATE",
        "LOW_OCR_CONFIDENCE",
        "SEGMENT_OVERSIZED",
    }
)

# Fields on vision-extracted records that must trigger needs_review if unverified in source text.
VISION_REVIEW_FIELDS: frozenset[str] = frozenset({"total", "supplier_name"})

NUMERIC_TOKEN_RE = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?")

CURRENCY_SYMBOL_PATTERNS: dict[str, tuple[str, ...]] = {
    "USD": (r"\$", r"\bUS\$"),
    "EUR": (r"€",),
    "GBP": (r"£",),
    "JPY": (r"¥",),
    "CNY": (r"¥", r"\bRMB\b"),
    "INR": (r"₹", r"\bRs\.?\b"),
    "BDT": (r"৳", r"\bTk\.?\b", r"\bTaka\b"),
    "CAD": (r"\bCA\$", r"\bC\$", r"\$"),
    "AUD": (r"\bAU\$", r"\bA\$", r"\$"),
}


def get_required_fields(document_type: str) -> tuple[str, ...]:
    """Return required header fields for a document type."""
    if document_type.strip().lower() == "receipt":
        return RECEIPT_REQUIRED_FIELDS
    return INVOICE_REQUIRED_FIELDS


def _is_missing_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def get_missing_required_fields(doc: Any) -> list[str]:
    """Return names of required fields that are null/blank on an ExtractedDocument or RecordSnapshot."""
    doc_type = getattr(doc, "document_type", "invoice") or "invoice"
    missing: list[str] = []
    for field_name in get_required_fields(doc_type):
        if _is_missing_value(getattr(doc, field_name, None)):
            missing.append(field_name)
    return missing


def check_missing_required_fields(record: RecordSnapshot) -> list[ValidationFinding]:
    """Flag missing required fields according to document_type (receipts need no invoice_number/customer)."""
    doc_type = record.document_type.strip().lower()
    findings: list[ValidationFinding] = []
    for field_name in get_missing_required_fields(record):
        findings.append(
            ValidationFinding(
                code="MISSING_REQUIRED_FIELD",
                severity="error",
                field=field_name,
                message=f"Required field '{field_name}' is missing on {doc_type}.",
            )
        )
    return findings


def check_bad_numbers(
    record: RecordSnapshot,
    *,
    raw_numeric_values: Mapping[str, str] | None = None,
) -> list[ValidationFinding]:
    """Flag unparseable raw numeric strings, non-finite Decimals, negative amounts, or non-positive quantities."""
    findings: list[ValidationFinding] = []
    flagged_fields: set[str] = set()

    if raw_numeric_values:
        for field_name, raw_val in raw_numeric_values.items():
            parsed, ok = parse_decimal(raw_val)
            if not ok or (parsed is not None and not parsed.is_finite()):
                flagged_fields.add(field_name)
                findings.append(
                    ValidationFinding(
                        code="BAD_NUMBER",
                        severity="error",
                        field=field_name,
                        message=f"Field '{field_name}' has invalid numeric value '{raw_val}'.",
                        actual_value=raw_val,
                    )
                )

    header_money_fields = ("subtotal", "tax", "discount", "shipping", "total")
    for field_name in header_money_fields:
        if field_name in flagged_fields:
            continue
        val: Decimal | None = getattr(record, field_name)
        if val is None:
            continue
        if not val.is_finite():
            findings.append(
                ValidationFinding(
                    code="BAD_NUMBER",
                    severity="error",
                    field=field_name,
                    message=f"Field '{field_name}' is not a finite number.",
                    actual_value=str(val),
                )
            )
        elif field_name != "discount" and val < Decimal("0"):
            findings.append(
                ValidationFinding(
                    code="BAD_NUMBER",
                    severity="error",
                    field=field_name,
                    message=f"Field '{field_name}' cannot be negative ({format_money(val)}).",
                    actual_value=format_money(val),
                )
            )

    for idx, item in enumerate(record.line_items):
        qty_field = f"line_items[{idx}].quantity"
        if item.quantity is not None and qty_field not in flagged_fields:
            if not item.quantity.is_finite():
                findings.append(
                    ValidationFinding(
                        code="BAD_NUMBER",
                        severity="error",
                        field=qty_field,
                        message=f"Line item {idx + 1} quantity is not finite.",
                        actual_value=str(item.quantity),
                    )
                )
            elif item.quantity <= Decimal("0"):
                findings.append(
                    ValidationFinding(
                        code="BAD_NUMBER",
                        severity="error",
                        field=qty_field,
                        message=(
                            f"Line item {idx + 1} quantity must be positive "
                            f"(got {format_quantity(item.quantity)})."
                        ),
                        actual_value=format_quantity(item.quantity),
                    )
                )

        for sub_name, val in (("unit_price", item.unit_price), ("amount", item.amount)):
            sub_field = f"line_items[{idx}].{sub_name}"
            if val is None or sub_field in flagged_fields:
                continue
            if not val.is_finite():
                findings.append(
                    ValidationFinding(
                        code="BAD_NUMBER",
                        severity="error",
                        field=sub_field,
                        message=f"Line item {idx + 1} {sub_name} is not finite.",
                        actual_value=str(val),
                    )
                )
            elif val < Decimal("0"):
                findings.append(
                    ValidationFinding(
                        code="BAD_NUMBER",
                        severity="error",
                        field=sub_field,
                        message=(
                            f"Line item {idx + 1} {sub_name} cannot be negative "
                            f"({format_money(val)})."
                        ),
                        actual_value=format_money(val),
                    )
                )

    return findings


def check_line_item_math(
    record: RecordSnapshot,
    *,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> list[ValidationFinding]:
    """Verify quantity * unit_price == amount (within tolerance) for every populated line item."""
    findings: list[ValidationFinding] = []
    for idx, item in enumerate(record.line_items):
        if item.quantity is None or item.unit_price is None or item.amount is None:
            continue
        if not (item.quantity.is_finite() and item.unit_price.is_finite() and item.amount.is_finite()):
            continue
        expected = item.quantity * item.unit_price
        if abs(expected - item.amount) > tolerance:
            findings.append(
                ValidationFinding(
                    code="LINE_ITEM_MATH_MISMATCH",
                    severity="error",
                    field=f"line_items[{idx}].amount",
                    message=(
                        f"Line item {idx + 1}: quantity ({format_quantity(item.quantity)}) x "
                        f"unit_price ({format_money(item.unit_price)}) = {format_money(expected)}, "
                        f"which differs from amount ({format_money(item.amount)})."
                    ),
                    expected_value=format_money(expected),
                    actual_value=format_money(item.amount),
                )
            )
    return findings


def check_line_sum_equals_subtotal(
    record: RecordSnapshot,
    *,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> list[ValidationFinding]:
    """Verify sum(line_items.amount) == subtotal when subtotal and all line amounts are present."""
    if record.subtotal is None or not record.subtotal.is_finite() or not record.line_items:
        return []
    if any(item.amount is None or not item.amount.is_finite() for item in record.line_items):
        return []

    line_sum = sum((item.amount for item in record.line_items if item.amount is not None), Decimal("0"))
    if abs(line_sum - record.subtotal) > tolerance:
        return [
            ValidationFinding(
                code="LINE_SUM_MISMATCH",
                severity="error",
                field="subtotal",
                message=(
                    f"Sum of {len(record.line_items)} line item amounts ({format_money(line_sum)}) "
                    f"differs from subtotal ({format_money(record.subtotal)})."
                ),
                expected_value=format_money(line_sum),
                actual_value=format_money(record.subtotal),
            )
        ]
    return []


def check_total_math(
    record: RecordSnapshot,
    *,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
) -> list[ValidationFinding]:
    """Verify subtotal + tax + shipping - discount == total (within small tolerance)."""
    if record.subtotal is None or record.total is None:
        return []
    tax = record.tax if record.tax is not None else Decimal("0")
    shipping = record.shipping if record.shipping is not None else Decimal("0")
    discount = abs(record.discount) if record.discount is not None else Decimal("0")
    if not all(v.is_finite() for v in (record.subtotal, tax, shipping, discount, record.total)):
        return []

    expected = record.subtotal + tax + shipping - discount
    if abs(expected - record.total) > tolerance:
        return [
            ValidationFinding(
                code="TOTAL_MATH_MISMATCH",
                severity="error",
                field="total",
                message=(
                    f"subtotal ({format_money(record.subtotal)}) + tax ({format_money(tax)}) "
                    f"+ shipping ({format_money(shipping)}) - discount ({format_money(discount)}) "
                    f"= {format_money(expected)}, which differs from total ({format_money(record.total)})."
                ),
                expected_value=format_money(expected),
                actual_value=format_money(record.total),
            )
        ]
    return []


def check_invoice_date(
    record: RecordSnapshot,
    *,
    today: date | None = None,
    min_year: int = 1970,
    max_future_days: int = 0,
) -> list[ValidationFinding]:
    """Flag impossible calendar dates, implausible years, and future invoice dates."""
    ref_today = today or date.today()
    findings: list[ValidationFinding] = []

    if record.invoice_date is None:
        if record.invoice_date_raw and record.invoice_date_raw.strip():
            findings.append(
                ValidationFinding(
                    code="IMPOSSIBLE_DATE",
                    severity="error",
                    field="invoice_date",
                    message=(
                        f"Invoice date '{record.invoice_date_raw.strip()}' could not be parsed "
                        "as a valid calendar date."
                    ),
                    actual_value=record.invoice_date_raw.strip(),
                )
            )
        return findings

    if record.invoice_date.year < min_year or record.invoice_date.year > ref_today.year + 10:
        findings.append(
            ValidationFinding(
                code="IMPOSSIBLE_DATE",
                severity="error",
                field="invoice_date",
                message=(
                    f"Invoice date {record.invoice_date.isoformat()} has an implausible year "
                    f"(expected {min_year}..{ref_today.year})."
                ),
                actual_value=record.invoice_date.isoformat(),
            )
        )
        return findings

    max_allowed = ref_today + timedelta(days=max_future_days)
    if record.invoice_date > max_allowed:
        findings.append(
            ValidationFinding(
                code="FUTURE_DATE",
                severity="error",
                field="invoice_date",
                message=(
                    f"Invoice date {record.invoice_date.isoformat()} is in the future "
                    f"(reference date: {ref_today.isoformat()})."
                ),
                expected_value=f"<= {max_allowed.isoformat()}",
                actual_value=record.invoice_date.isoformat(),
            )
        )
    return findings


def _extract_source_decimals(raw_text: str) -> set[Decimal]:
    """Parse every numeric token in raw_text into a Decimal set for exact numeric lookup."""
    nums: set[Decimal] = set()
    for match in NUMERIC_TOKEN_RE.finditer(raw_text):
        token = match.group(0).replace(",", "")
        try:
            val = Decimal(token)
        except InvalidOperation:
            continue
        if val.is_finite():
            nums.add(val)
    return nums


def _normalize_alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFKC", text).lower())


def _normalize_words(text: str) -> str:
    cleaned = unicodedata.normalize("NFKC", text).lower()
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _date_in_source(inv_date: date, date_raw: str | None, raw_text: str) -> bool:
    if inv_date.isoformat() in raw_text:
        return True
    lowered = re.sub(r"\s+", " ", raw_text).lower()
    if date_raw and re.sub(r"\s+", " ", date_raw).strip().lower() in lowered:
        return True

    day_no_pad = str(inv_date.day)
    mon_no_pad = str(inv_date.month)
    candidates = {
        inv_date.strftime("%Y/%m/%d"),
        inv_date.strftime("%d/%m/%Y"),
        inv_date.strftime("%m/%d/%Y"),
        inv_date.strftime("%d-%m-%Y"),
        inv_date.strftime("%m-%d-%Y"),
        inv_date.strftime("%d.%m.%Y"),
        inv_date.strftime("%d %b %Y").lower(),
        inv_date.strftime("%d-%b-%Y").lower(),
        inv_date.strftime("%b %d, %Y").lower(),
        inv_date.strftime("%b %d %Y").lower(),
        inv_date.strftime("%d %B %Y").lower(),
        inv_date.strftime("%B %d, %Y").lower(),
        f"{day_no_pad} {inv_date.strftime('%b %Y').lower()}",
        f"{inv_date.strftime('%b').lower()} {day_no_pad}, {inv_date.year}",
        f"{day_no_pad}/{mon_no_pad}/{inv_date.year}",
        f"{mon_no_pad}/{day_no_pad}/{inv_date.year}",
    }
    return any(cand in lowered for cand in candidates)


def _currency_in_source(currency: str, raw_text: str) -> bool:
    code = currency.strip().upper()
    if re.search(rf"\b{re.escape(code)}\b", raw_text, flags=re.IGNORECASE):
        return True
    for pattern in CURRENCY_SYMBOL_PATTERNS.get(code, ()):
        if re.search(pattern, raw_text, flags=re.IGNORECASE):
            return True
    return False


def _supplier_in_source(supplier_name: str, raw_text: str) -> bool:
    norm_source = _normalize_words(raw_text)
    norm_supplier = _normalize_words(supplier_name)
    if not norm_supplier:
        return True
    if norm_supplier in norm_source:
        return True
    stripped = re.sub(r"\s+", " ", CORP_SUFFIX_RE.sub(" ", norm_supplier)).strip()
    tokens = [t for t in stripped.split() if len(t) >= 2]
    if not tokens:
        return True
    return all(token in norm_source for token in tokens)


def check_values_in_source_text(record: RecordSnapshot) -> list[ValidationFinding]:
    """Verify extracted header/money values actually appear in the source text.

    For vision-extracted records (where OCR raw_text was known-degraded), findings are
    emitted with severity='warning'; an unverified total or supplier_name still requires
    manual review (including when OCR raw_text is empty).
    """
    raw_text = record.raw_text or ""
    if not raw_text.strip():
        if record.extraction_mode != "gemini_vision":
            return []
        unverified_findings: list[ValidationFinding] = []
        if record.supplier_name:
            unverified_findings.append(
                ValidationFinding(
                    code="VALUE_NOT_IN_SOURCE",
                    severity="warning",
                    field="supplier_name",
                    message=(
                        f"Vision-extracted supplier_name '{record.supplier_name}' could not be "
                        "verified because OCR source text is empty."
                    ),
                    actual_value=record.supplier_name,
                )
            )
        if record.total is not None and record.total.is_finite():
            unverified_findings.append(
                ValidationFinding(
                    code="VALUE_NOT_IN_SOURCE",
                    severity="warning",
                    field="total",
                    message=(
                        f"Vision-extracted total ({format_money(record.total)}) could not be "
                        "verified because OCR source text is empty."
                    ),
                    actual_value=format_money(record.total),
                )
            )
        return unverified_findings

    severity = "warning" if record.extraction_mode == "gemini_vision" else "error"
    findings: list[ValidationFinding] = []
    source_alnum = _normalize_alnum(raw_text)
    source_numbers = _extract_source_decimals(raw_text)

    if record.invoice_number:
        raw_inv = record.invoice_number.strip()
        norm_inv = (normalize_invoice_number(raw_inv) or "").lower()
        if raw_inv.lower() not in raw_text.lower() and (not norm_inv or norm_inv not in source_alnum):
            findings.append(
                ValidationFinding(
                    code="VALUE_NOT_IN_SOURCE",
                    severity=severity,
                    field="invoice_number",
                    message=f"Extracted invoice_number '{raw_inv}' was not found in source text.",
                    actual_value=raw_inv,
                )
            )

    if record.supplier_name and not _supplier_in_source(record.supplier_name, raw_text):
        findings.append(
            ValidationFinding(
                code="VALUE_NOT_IN_SOURCE",
                severity=severity,
                field="supplier_name",
                message=f"Extracted supplier_name '{record.supplier_name}' was not found in source text.",
                actual_value=record.supplier_name,
            )
        )

    if record.invoice_date is not None and not _date_in_source(
        record.invoice_date, record.invoice_date_raw, raw_text
    ):
        findings.append(
            ValidationFinding(
                code="VALUE_NOT_IN_SOURCE",
                severity=severity,
                field="invoice_date",
                message=(
                    f"Extracted invoice_date '{record.invoice_date.isoformat()}' "
                    "was not found in source text."
                ),
                actual_value=record.invoice_date.isoformat(),
            )
        )

    if record.currency and not _currency_in_source(record.currency, raw_text):
        findings.append(
            ValidationFinding(
                code="VALUE_NOT_IN_SOURCE",
                severity=severity,
                field="currency",
                message=f"Extracted currency '{record.currency}' was not found in source text.",
                actual_value=record.currency,
            )
        )

    for field_name in ("subtotal", "tax", "discount", "shipping", "total"):
        val: Decimal | None = getattr(record, field_name)
        if val is None or not val.is_finite():
            continue
        candidates = {val, -val} if field_name == "discount" else {val}
        if not any(c in source_numbers for c in candidates):
            findings.append(
                ValidationFinding(
                    code="VALUE_NOT_IN_SOURCE",
                    severity=severity,
                    field=field_name,
                    message=f"Extracted {field_name} ({format_money(val)}) was not found in source text.",
                    actual_value=format_money(val),
                )
            )

    for idx, item in enumerate(record.line_items):
        if item.amount is not None and item.amount.is_finite() and item.amount not in source_numbers:
            findings.append(
                ValidationFinding(
                    code="VALUE_NOT_IN_SOURCE",
                    severity=severity,
                    field=f"line_items[{idx}].amount",
                    message=(
                        f"Extracted line item {idx + 1} amount ({format_money(item.amount)}) "
                        "was not found in source text."
                    ),
                    actual_value=format_money(item.amount),
                )
            )

    return findings


def validate_record(
    record: RecordSnapshot,
    *,
    today: date | None = None,
    tolerance: Decimal = DEFAULT_MATH_TOLERANCE,
    raw_numeric_values: Mapping[str, str] | None = None,
) -> list[ValidationFinding]:
    """Run all single-record pure validation rules in deterministic order."""
    findings: list[ValidationFinding] = []
    findings.extend(check_missing_required_fields(record))
    findings.extend(check_bad_numbers(record, raw_numeric_values=raw_numeric_values))
    findings.extend(check_line_item_math(record, tolerance=tolerance))
    findings.extend(check_line_sum_equals_subtotal(record, tolerance=tolerance))
    findings.extend(check_total_math(record, tolerance=tolerance))
    findings.extend(check_invoice_date(record, today=today))
    findings.extend(check_values_in_source_text(record))
    return findings


def determine_needs_review(
    findings: Sequence[ValidationFinding],
    uncertain_fields: Sequence[str] = (),
) -> bool:
    """Return True if any serious issue or uncertain extraction field requires manual review."""
    if uncertain_fields:
        return True
    for finding in findings:
        if finding.severity == "error":
            return True
        if finding.code in SERIOUS_WARNING_CODES:
            return True
        if finding.code == "VALUE_NOT_IN_SOURCE" and finding.field in VISION_REVIEW_FIELDS:
            return True
    return False
