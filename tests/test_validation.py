"""Table-driven pure validation unit tests and offline OCR vision-fallback tests.

Never calls the real Gemini API.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.extraction.client import FakeGenAIClient
from app.extraction.extractor import normalize_currency
from app.models import ProcessingEvent, ValidationIssue
from app.schemas import LLMExtractionResult
from app.validation import (
    LineItemSnapshot,
    RecordSnapshot,
    ValidationFinding,
    check_bad_numbers,
    check_invoice_date,
    check_line_item_math,
    check_line_sum_equals_subtotal,
    check_missing_required_fields,
    check_total_math,
    check_values_in_source_text,
    determine_needs_review,
    validate_record,
)
from app.worker.tasks import process_document
from tests.conftest import TEST_API_KEY

SAMPLES_DIR = Path("samples")
HEADERS = {"X-API-Key": TEST_API_KEY}


def _clean_invoice(**overrides) -> RecordSnapshot:
    base = dict(
        id=uuid.uuid4(),
        original_filename="inv.pdf",
        source_kind="pdf",
        document_type="invoice",
        extraction_mode="gemini_text",
        invoice_number="POS-1001",
        invoice_date=date(2026, 11, 3),
        invoice_date_raw="2026-11-03",
        supplier_name="Padma Office Supplies Ltd",
        customer_name="Demo Care Services Ltd",
        currency="BDT",
        subtotal=Decimal("3770.00"),
        tax=Decimal("565.50"),
        discount=None,
        shipping=None,
        total=Decimal("4335.50"),
        line_items=(
            LineItemSnapshot(0, "Hand sanitizer 1L", Decimal("6"), Decimal("320.00"), Decimal("1920.00")),
            LineItemSnapshot(1, "A4 paper ream", Decimal("3"), Decimal("450.00"), Decimal("1350.00")),
            LineItemSnapshot(2, "Network cable 10m", Decimal("2"), Decimal("250.00"), Decimal("500.00")),
        ),
        raw_text=(
            "TAX INVOICE\nPadma Office Supplies Ltd\nInvoice No: POS-1001\nDate: 2026-11-03\n"
            "Bill To: Demo Care Services Ltd\nCurrency: BDT\n"
            "Hand sanitizer 1L 6 320.00 1920.00\n"
            "A4 paper ream 3 450.00 1350.00\n"
            "Network cable 10m 2 250.00 500.00\n"
            "Subtotal: 3770.00\nTax: 565.50\nTotal: 4335.50\n"
        ),
    )
    base.update(overrides)
    return RecordSnapshot(**base)


# ---------------------------------------------------------------------------
# 1. Currency normalization (ISO 4217 without hardcoded replacements)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("BDT", "BDT"),
        ("usd", "USD"),
        (" EUR ", "EUR"),
        ("BOT", None),
        ("XYZ", None),
        ("BD", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_currency_uses_iso_4217(raw: str | None, expected: str | None) -> None:
    assert normalize_currency(raw) == expected


# ---------------------------------------------------------------------------
# 2. Missing required fields (receipt needs no invoice_number or customer_name)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "expected_missing_fields"),
    [
        ({}, []),
        ({"invoice_number": None}, ["invoice_number"]),
        ({"customer_name": None, "currency": None}, ["customer_name", "currency"]),
        (
            {"document_type": "receipt", "invoice_number": None, "customer_name": None},
            [],
        ),
        (
            {"document_type": "receipt", "invoice_number": None, "customer_name": None, "total": None},
            ["total"],
        ),
        (
            {"document_type": "receipt", "supplier_name": "   ", "invoice_date": None},
            ["invoice_date", "supplier_name"],
        ),
    ],
)
def test_missing_required_fields_table(
    overrides: dict,
    expected_missing_fields: list[str],
) -> None:
    rec = _clean_invoice(**overrides)
    findings = check_missing_required_fields(rec)
    assert [f.field for f in findings] == expected_missing_fields
    assert all(f.code == "MISSING_REQUIRED_FIELD" and f.severity == "error" for f in findings)


# ---------------------------------------------------------------------------
# 3. Bad numbers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "raw_nums", "expected_fields"),
    [
        ({}, None, []),
        ({"total": Decimal("-10.00")}, None, ["total"]),
        ({"subtotal": Decimal("-1.00"), "tax": Decimal("-0.50")}, None, ["subtotal", "tax"]),
        ({"total": Decimal("NaN")}, None, ["total"]),
        ({"shipping": Decimal("Infinity")}, None, ["shipping"]),
        (
            {
                "line_items": (
                    LineItemSnapshot(0, "Item", Decimal("0"), Decimal("10.00"), Decimal("0.00")),
                )
            },
            None,
            ["line_items[0].quantity"],
        ),
        (
            {
                "line_items": (
                    LineItemSnapshot(0, "Item", Decimal("-2"), Decimal("-5.00"), Decimal("-10.00")),
                )
            },
            None,
            ["line_items[0].quantity", "line_items[0].unit_price", "line_items[0].amount"],
        ),
        ({}, {"total": "12.3.4", "tax": "bad_num"}, ["total", "tax"]),
    ],
)
def test_bad_numbers_table(
    overrides: dict,
    raw_nums: dict[str, str] | None,
    expected_fields: list[str],
) -> None:
    rec = _clean_invoice(**overrides)
    findings = check_bad_numbers(rec, raw_numeric_values=raw_nums)
    assert [f.field for f in findings] == expected_fields
    assert all(f.code == "BAD_NUMBER" and f.severity == "error" for f in findings)


# ---------------------------------------------------------------------------
# 4. Line item math: quantity x unit_price == amount
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("qty", "unit_price", "amount", "expect_error"),
    [
        (Decimal("6"), Decimal("320.00"), Decimal("1920.00"), False),
        (Decimal("3"), Decimal("0.3333"), Decimal("1.00"), False),  # 0.9999 vs 1.00 within 0.02
        (Decimal("2"), Decimal("10.00"), Decimal("20.02"), False),  # exact tolerance boundary
        (Decimal("2"), Decimal("10.00"), Decimal("20.03"), True),
        (Decimal("5"), Decimal("100.00"), Decimal("450.00"), True),
        (None, Decimal("100.00"), Decimal("450.00"), False),  # missing qty skipped
    ],
)
def test_line_item_math_table(
    qty: Decimal | None,
    unit_price: Decimal | None,
    amount: Decimal | None,
    expect_error: bool,
) -> None:
    rec = _clean_invoice(
        line_items=(LineItemSnapshot(0, "Widget", qty, unit_price, amount),)
    )
    findings = check_line_item_math(rec)
    assert bool(findings) is expect_error
    if expect_error:
        assert findings[0].code == "LINE_ITEM_MATH_MISMATCH"
        assert findings[0].severity == "error"
        assert findings[0].field == "line_items[0].amount"


# ---------------------------------------------------------------------------
# 5. Line sum == subtotal
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("amounts", "subtotal", "expect_error"),
    [
        ((Decimal("0.10"), Decimal("0.20")), Decimal("0.30"), False),
        ((Decimal("100.00"), Decimal("50.00")), Decimal("150.02"), False),
        ((Decimal("100.00"), Decimal("50.00")), Decimal("150.03"), True),
        ((Decimal("100.00"), Decimal("50.00")), Decimal("175.00"), True),
        ((Decimal("100.00"), None), Decimal("175.00"), False),  # incomplete line amounts skipped
        ((), Decimal("100.00"), False),
    ],
)
def test_line_sum_equals_subtotal_table(
    amounts: tuple[Decimal | None, ...],
    subtotal: Decimal,
    expect_error: bool,
) -> None:
    items = tuple(
        LineItemSnapshot(i, f"Item {i}", None, None, amt)
        for i, amt in enumerate(amounts)
    )
    rec = _clean_invoice(line_items=items, subtotal=subtotal)
    findings = check_line_sum_equals_subtotal(rec)
    assert bool(findings) is expect_error
    if expect_error:
        assert findings[0].code == "LINE_SUM_MISMATCH"
        assert findings[0].severity == "error"
        assert findings[0].field == "subtotal"


# ---------------------------------------------------------------------------
# 6. Total math: subtotal + tax + shipping - discount == total
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("subtotal", "tax", "shipping", "discount", "total", "expect_error"),
    [
        (Decimal("100.00"), Decimal("15.00"), None, None, Decimal("115.00"), False),
        (Decimal("100.00"), Decimal("10.00"), Decimal("25.00"), Decimal("5.00"), Decimal("130.00"), False),
        (Decimal("100.00"), Decimal("15.00"), None, None, Decimal("115.02"), False),  # within 0.02
        (Decimal("100.00"), Decimal("15.00"), None, None, Decimal("115.03"), True),
        (Decimal("23370.00"), Decimal("3505.50"), None, None, Decimal("26925.50"), True),
        (Decimal("100.00"), Decimal("10.00"), Decimal("20.00"), Decimal("15.00"), Decimal("120.00"), True),
        (None, Decimal("15.00"), None, None, Decimal("115.00"), False),
    ],
)
def test_total_math_table(
    subtotal: Decimal | None,
    tax: Decimal | None,
    shipping: Decimal | None,
    discount: Decimal | None,
    total: Decimal | None,
    expect_error: bool,
) -> None:
    rec = _clean_invoice(
        subtotal=subtotal,
        tax=tax,
        shipping=shipping,
        discount=discount,
        total=total,
    )
    findings = check_total_math(rec)
    assert bool(findings) is expect_error
    if expect_error:
        assert findings[0].code == "TOTAL_MATH_MISMATCH"
        assert findings[0].severity == "error"
        assert findings[0].field == "total"


# ---------------------------------------------------------------------------
# 7. Impossible or future dates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("inv_date", "inv_date_raw", "today", "expected_code"),
    [
        (date(2026, 11, 3), "2026-11-03", date(2026, 12, 28), None),
        (date(2026, 12, 28), "2026-12-28", date(2026, 12, 28), None),
        (date(2026, 12, 29), "2026-12-29", date(2026, 12, 28), "FUTURE_DATE"),
        (date(2027, 5, 1), "2027-05-01", date(2026, 12, 28), "FUTURE_DATE"),
        (None, "2026-02-30", date(2026, 12, 28), "IMPOSSIBLE_DATE"),
        (None, "32/13/2026", date(2026, 12, 28), "IMPOSSIBLE_DATE"),
        (date(1965, 1, 1), "1965-01-01", date(2026, 12, 28), "IMPOSSIBLE_DATE"),
        (None, None, date(2026, 12, 28), None),
    ],
)
def test_invoice_date_table(
    inv_date: date | None,
    inv_date_raw: str | None,
    today: date,
    expected_code: str | None,
) -> None:
    rec = _clean_invoice(invoice_date=inv_date, invoice_date_raw=inv_date_raw)
    findings = check_invoice_date(rec, today=today)
    if expected_code is None:
        assert findings == []
    else:
        assert len(findings) == 1
        assert findings[0].code == expected_code
        assert findings[0].severity == "error"
        assert findings[0].field == "invoice_date"


# ---------------------------------------------------------------------------
# 8. Value not found in source text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "expected_fields", "expected_severity"),
    [
        ({}, [], None),
        # Comma-formatted amounts, unpadded decimals, and currency symbols match cleanly
        (
            {
                "currency": "USD",
                "invoice_date": date(2026, 3, 14),
                "invoice_date_raw": "14 Mar 2026",
                "subtotal": Decimal("3770.00"),
                "tax": Decimal("565.50"),
                "total": Decimal("4335.50"),
                "line_items": (),
                "raw_text": (
                    "Padma Office Supplies Ltd\nINV: POS-1001\nDate: 14 Mar 2026\n"
                    "Subtotal: $3,770\nTax: $565.5\nTotal: $4,335.50\n"
                ),
            },
            [],
            None,
        ),
        # Hallucinated values on text extraction -> error
        (
            {"total": Decimal("9999.00")},
            ["total"],
            "error",
        ),
        (
            {"invoice_number": "HALLUCINATED-999", "supplier_name": "Ghost Vendor"},
            ["invoice_number", "supplier_name"],
            "error",
        ),
        # Vision-corrected OCR typo (e.g. OCR had BOT, vision extracted BDT) -> warning (non-blocking)
        (
            {
                "extraction_mode": "gemini_vision",
                "currency": "BDT",
                "raw_text": (
                    "TAX INVOICE\nPadma Office Supplies Ltd\nInvoice No: POS-1001\nDate: 2026-11-03\n"
                    "Currency: BOT\n"
                    "Hand sanitizer 1L 6 320.00 1920.00\n"
                    "A4 paper ream 3 450.00 1350.00\n"
                    "Network cable 10m 2 250.00 500.00\n"
                    "Subtotal: 3770.00\nTax: 565.50\nTotal: 4335.50\n"
                ),
            },
            ["currency"],
            "warning",
        ),
    ],
)
def test_values_in_source_text_table(
    overrides: dict,
    expected_fields: list[str],
    expected_severity: str | None,
) -> None:
    rec = _clean_invoice(**overrides)
    findings = check_values_in_source_text(rec)
    assert [f.field for f in findings] == expected_fields
    if expected_severity is not None:
        assert all(f.code == "VALUE_NOT_IN_SOURCE" and f.severity == expected_severity for f in findings)


# ---------------------------------------------------------------------------
# 9. needs_review decision rule
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("findings", "uncertain", "expected_review"),
    [
        ([], (), False),
        ([ValidationFinding("UNMATCHED_RECORD", "warning", "invoice_number", "unmatched")], (), False),
        ([ValidationFinding("VALUE_NOT_IN_SOURCE", "warning", "currency", "ocr diff")], (), False),
        ([ValidationFinding("TOTAL_MATH_MISMATCH", "error", "total", "bad total")], (), True),
        ([ValidationFinding("LIKELY_DUPLICATE", "warning", "total", "likely dup")], (), True),
        ([ValidationFinding("LOW_OCR_CONFIDENCE", "warning", None, "low ocr")], (), True),
        ([], ("tax",), True),
    ],
)
def test_determine_needs_review_table(
    findings: list[ValidationFinding],
    uncertain: tuple[str, ...],
    expected_review: bool,
) -> None:
    assert determine_needs_review(findings, uncertain) is expected_review


def test_validate_record_clean_invoice_has_zero_findings() -> None:
    rec = _clean_invoice()
    findings = validate_record(rec, today=date(2026, 12, 28))
    assert findings == []
    assert determine_needs_review(findings) is False


# ---------------------------------------------------------------------------
# 10. OCR missing-required-field capped vision fallback (offline, FakeGenAIClient)
# ---------------------------------------------------------------------------


def test_ocr_missing_required_field_triggers_capped_vision_fallback(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
) -> None:
    """When an OCR page (like 09_two_page.tiff page 1 with BOT) returns currency=None,
    the worker retries that segment with Gemini vision up to VISION_MAX_PAGES_PER_JOB.
    """
    default_fake = FakeGenAIClient()

    def vision_aware_fake(prompt: str, images=None) -> LLMExtractionResult:
        res = default_fake.extract_invoice(prompt, images=images)
        if images:
            # Simulate Gemini vision reading the crisp page image directly
            res.currency = "BDT"
            res.subtotal = "23520.00" if res.invoice_number == "MMT-2100" else res.subtotal
            res.tax = "3528.00" if res.invoice_number == "MMT-2100" else res.tax
            res.total = "27048.00" if res.invoice_number == "MMT-2100" else res.total
        return res

    fake = FakeGenAIClient(response=vision_aware_fake)
    tiff_path = SAMPLES_DIR / "09_two_page.tiff"
    with tiff_path.open("rb") as f:
        up = api_client.post(
            "/documents",
            headers=HEADERS,
            files={"file": (tiff_path.name, f, "image/tiff")},
        )
    assert up.status_code == 202
    doc_id = uuid.UUID(up.json()["id"])
    job_id = uuid.UUID(up.json()["job_id"])

    process_document(
        doc_id,
        job_id,
        session=db_session,
        settings=test_settings,
        genai_client=fake,
        today=date(2026, 12, 28),
    )

    res = api_client.get(f"/documents/{doc_id}/result", headers=HEADERS).json()
    page1 = res["records"][0]
    assert page1["invoice_number"] == "MMT-2100"
    assert page1["currency"] == "BDT"
    assert page1["extraction_mode"] == "gemini_vision"
    assert len(fake.vision_calls) >= 1

    events = db_session.scalars(
        select(ProcessingEvent).where(ProcessingEvent.source_file_id == doc_id)
    ).all()
    event_types = {ev.event_type for ev in events}
    assert "vision_fallback_missing_field" in event_types
    assert "validation_completed" in event_types
    assert "job_completed" in event_types


def test_ocr_missing_required_field_respects_vision_budget_cap(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
) -> None:
    test_settings.vision_max_pages_per_job = 0
    fake = FakeGenAIClient()

    tiff_path = SAMPLES_DIR / "09_two_page.tiff"
    with tiff_path.open("rb") as f:
        up = api_client.post(
            "/documents",
            headers=HEADERS,
            files={"file": (tiff_path.name, f, "image/tiff")},
        )
    assert up.status_code == 202
    doc_id = uuid.UUID(up.json()["id"])
    job_id = uuid.UUID(up.json()["job_id"])

    process_document(
        doc_id,
        job_id,
        session=db_session,
        settings=test_settings,
        genai_client=fake,
        today=date(2026, 12, 28),
    )

    assert len(fake.vision_calls) == 0
    res = api_client.get(f"/documents/{doc_id}/result", headers=HEADERS).json()
    page1 = res["records"][0]
    assert page1["currency"] is None
    assert page1["needs_review"] is True
    codes = {issue["code"] for issue in page1["validation_issues"]}
    assert "MISSING_REQUIRED_FIELD" in codes
    assert "LOW_OCR_CONFIDENCE" in codes


def test_digital_pdf_missing_required_field_does_not_trigger_vision_fallback(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
) -> None:
    """03_invoice_missing_number.pdf is a digital PDF, not an OCR page -> 1 LLM call, 0 vision calls."""
    fake = FakeGenAIClient()
    pdf_path = SAMPLES_DIR / "03_invoice_missing_number.pdf"
    with pdf_path.open("rb") as f:
        up = api_client.post(
            "/documents",
            headers=HEADERS,
            files={"file": (pdf_path.name, f, "application/pdf")},
        )
    assert up.status_code == 202
    doc_id = uuid.UUID(up.json()["id"])
    job_id = uuid.UUID(up.json()["job_id"])

    process_document(
        doc_id,
        job_id,
        session=db_session,
        settings=test_settings,
        genai_client=fake,
        today=date(2026, 12, 28),
    )

    assert len(fake.calls) == 1
    assert len(fake.vision_calls) == 0
    res = api_client.get(f"/documents/{doc_id}/result", headers=HEADERS).json()
    rec = res["result"]
    assert rec["needs_review"] is True
    missing_issues = [
        i for i in rec["validation_issues"] if i["code"] == "MISSING_REQUIRED_FIELD"
    ]
    assert len(missing_issues) == 1
    assert missing_issues[0]["field"] == "invoice_number"
    assert missing_issues[0]["severity"] == "error"

    stored = db_session.scalars(
        select(ValidationIssue).where(ValidationIssue.record_id == uuid.UUID(rec["id"]))
    ).all()
    assert any(i.code == "MISSING_REQUIRED_FIELD" and i.field_name == "invoice_number" for i in stored)
