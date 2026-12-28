"""Targeted gap-filling offline tests for parsing, OCR, spreadsheets, extraction, validation, API, and failures.

Never calls the real Gemini API. Uses FakeGenAIClient or mocked SDK objects.
"""

from __future__ import annotations

import io
import math
import uuid
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image, ImageDraw
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.extraction.client import (
    ExtractionClientError,
    FakeGenAIClient,
    GoogleGenAIClient,
)
from app.extraction.extractor import (
    coerce_llm_result,
    extract_document,
    normalize_invoice_number,
    normalize_supplier_name,
    parse_decimal,
    parse_iso_date,
)
from app.models import Record
from app.parsing.ocr import (
    ImageParseError,
    _has_suspicious_decimal_drop,
    extract_image_file,
    ocr_pil_image,
    preprocess_for_ocr,
)
from app.parsing.pdf import PDFParseError, _needs_ocr, extract_pdf_pages
from app.parsing.splitter import PageInput, split_pages_into_segments
from app.parsing.spreadsheet import SpreadsheetParseError, extract_spreadsheet
from app.schemas import ExtractionEvidence, LLMExtractionResult, LLMLineItem
from app.validation import (
    LineItemSnapshot,
    RecordSnapshot,
    check_invoice_date,
    check_total_math,
    check_values_in_source_text,
    determine_needs_review,
    validate_record,
)
from app.worker.tasks import process_document
from tests.conftest import TEST_API_KEY

HEADERS = {"X-API-Key": TEST_API_KEY}


def _make_pdf_bytes(lines: list[str]) -> bytes:
    escaped = [
        line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        for line in lines
    ]
    stream_lines = ["BT", "/F1 11 Tf", "50 750 Td"]
    for idx, text_line in enumerate(escaped):
        if idx > 0:
            stream_lines.append("0 -16 Td")
        stream_lines.append(f"({text_line}) Tj")
    stream_lines.append("ET")
    stream = "\n".join(stream_lines).encode("latin-1")

    objs: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream\nendobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


# ---------------------------------------------------------------------------
# 1. Parsing & splitting gaps
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "min_chars", "expected"),
    [
        ("A" * 50, 40, False),
        ("short text", 40, True),
        ("(cid:12)(cid:34)(cid:56)(cid:78)" * 4, 10, True),
        ("\ufffd" * 20 + "abcde", 10, True),
        ("Normal clean invoice text with total 100.00 and date 2026-11-01", 40, False),
    ],
)
def test_needs_ocr_detects_sparse_and_garbled_text(
    text: str, min_chars: int, expected: bool
) -> None:
    assert _needs_ocr(text, min_chars) is expected


def test_empty_pdf_and_blank_pdf_errors(tmp_path: Path) -> None:
    empty_pdf = tmp_path / "zero.pdf"
    empty_pdf.write_bytes(b"")
    with pytest.raises(PDFParseError) as exc_info:
        extract_pdf_pages(empty_pdf)
    assert exc_info.value.code == "EMPTY_FILE"

    # Valid 1-page PDF with no text raises NO_DIGITAL_TEXT when OCR fallback disabled
    blank_pdf = tmp_path / "blank.pdf"
    blank_pdf.write_bytes(_make_pdf_bytes([""]))
    with pytest.raises(PDFParseError) as exc_blank:
        extract_pdf_pages(blank_pdf, enable_ocr_fallback=False)
    assert exc_blank.value.code == "NO_DIGITAL_TEXT"


def test_windowed_pdf_parsing_across_multiple_windows(tmp_path: Path) -> None:
    eval_multi = Path("eval_data/21_multi_invoices.pdf")
    if not eval_multi.exists():
        pytest.skip("eval_data/21_multi_invoices.pdf not generated yet")
    parsed = extract_pdf_pages(eval_multi, window_pages=2, enable_ocr_fallback=False)
    assert parsed.total_pages == 6
    assert len(parsed.pages) == 6
    assert [p.page_number for p in parsed.pages] == [1, 2, 3, 4, 5, 6]


def test_splitter_page_counters_and_oversize_guard() -> None:
    pages = [
        PageInput(1, "Page 1 of 2\nTAX INVOICE\nAcme\nInvoice No: A-1\nLine 1"),
        PageInput(2, "Page 2 of 2\nContinued\nTotal: 500.00"),
        PageInput(3, "Page 1 of 1\nCASH RECEIPT\nShop\nTotal: 25.00"),
    ]
    segs = split_pages_into_segments(pages)
    assert len(segs) == 2
    assert (segs[0].page_start, segs[0].page_end) == (1, 2)
    assert (segs[1].page_start, segs[1].page_end) == (3, 3)

    # Oversize guard splits segments at max_pages_per_invoice and attaches warning
    long_pages = [
        PageInput(i, f"Continued invoice line item number {i} amount 10.00")
        for i in range(1, 6)
    ]
    over_segs = split_pages_into_segments(long_pages, max_pages_per_invoice=2)
    assert len(over_segs) == 3
    assert "SEGMENT_OVERSIZED" in over_segs[0].warnings
    assert "SEGMENT_OVERSIZED" in over_segs[1].warnings


# ---------------------------------------------------------------------------
# 2. OCR gaps
# ---------------------------------------------------------------------------


def test_ocr_blank_image_returns_blank_without_vision() -> None:
    white = Image.new("L", (400, 300), 255)
    res = ocr_pil_image(white)
    assert res.is_blank is True
    assert res.needs_vision is False
    assert res.ocr_confidence == Decimal("100.00")
    assert res.text == ""


def test_suspicious_decimal_drop_detection() -> None:
    dropped = "Subtotal: 1475000\nTax: 2212.50\nTotal: 16962.50"
    clean = "Subtotal: 14750.00\nTax: 2212.50\nTotal: 16962.50"
    no_decimals_at_all = "Subtotal: 14750\nTotal: 16962"
    assert _has_suspicious_decimal_drop(dropped) is True
    assert _has_suspicious_decimal_drop(clean) is False
    assert _has_suspicious_decimal_drop(no_decimals_at_all) is False


def test_preprocess_for_ocr_estimates_skew_on_rotated_text_image() -> None:
    img = Image.new("L", (900, 400), 255)
    draw = ImageDraw.Draw(img)
    for y in range(60, 320, 45):
        draw.rectangle([(80, y), (820, y + 14)], fill=20)
    rotated = img.rotate(4.0, expand=True, fillcolor=255)
    _gray, _thresh, deskew_angle, _osd, is_blank = preprocess_for_ocr(rotated)
    assert is_blank is False
    assert abs(deskew_angle) >= 2.0


def test_empty_image_file_raises_empty_file(tmp_path: Path) -> None:
    empty_img = tmp_path / "empty.png"
    empty_img.write_bytes(b"")
    with pytest.raises(ImageParseError) as exc_info:
        extract_image_file(empty_img)
    assert exc_info.value.code == "EMPTY_FILE"


# ---------------------------------------------------------------------------
# 3. Spreadsheet gaps
# ---------------------------------------------------------------------------


def test_spreadsheet_max_rows_limit_and_summary_footer_skip(tmp_path: Path) -> None:
    csv_path = tmp_path / "rows.csv"
    lines = ["Invoice No,Date,Supplier,Total,Currency"]
    for i in range(10):
        lines.append(f"INV-{i},2026-10-01,Acme Corp,100.00,USD")
    lines.append(",Total,,1000.00,")
    csv_path.write_text("\n".join(lines), encoding="utf-8")

    with pytest.raises(SpreadsheetParseError) as exc_info:
        extract_spreadsheet(csv_path, "csv", max_rows=5)
    assert exc_info.value.code == "TOO_MANY_ROWS"

    parsed = extract_spreadsheet(csv_path, "csv", max_rows=100)
    assert len(parsed.records) == 10  # summary "Total" row skipped


def test_spreadsheet_cp1252_csv_and_bad_numeric_capture(tmp_path: Path) -> None:
    csv_path = tmp_path / "cp1252.csv"
    content = (
        "Invoice No,Date,Supplier,Subtotal,Tax,Total,Currency\n"
        "INV-CP1,2026-10-01,Café Supplies Ltd,100.00,10.00,not_a_num,EUR\n"
    )
    csv_path.write_bytes(content.encode("cp1252"))
    parsed = extract_spreadsheet(csv_path, "csv")
    assert len(parsed.records) == 1
    ext = parsed.records[0].extracted
    assert ext is not None
    assert ext.supplier_name == "Café Supplies Ltd"
    assert ext.total is None
    assert "total" in ext.bad_numeric_fields
    assert "total" in ext.uncertain_fields


def test_xlsx_empty_sheet_skipped_and_denormalized_line_grouping(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "multi_lines.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Lines"
    ws.append(["Invoice No", "Date", "Supplier", "Description", "Qty", "Unit Price", "Amount", "Currency"])
    ws.append(["INV-G1", "2026-10-01", "Acme Ltd", "Item A", 2, "50.00", "100.00", "USD"])
    ws.append(["INV-G1", "2026-10-01", "Acme Ltd", "Item B", 1, "25.00", "25.00", "USD"])
    wb.create_sheet("BlankSheet")
    wb.save(xlsx_path)

    parsed = extract_spreadsheet(xlsx_path, "xlsx")
    assert parsed.total_sheets == 2
    assert len(parsed.records) == 1
    ext = parsed.records[0].extracted
    assert ext is not None
    assert len(ext.line_items) == 2


# ---------------------------------------------------------------------------
# 4. Extraction & client gaps
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected_val", "expected_ok"),
    [
        ("$1,234.56", Decimal("1234.56"), True),
        ("€99.50", Decimal("99.50"), True),
        ("(45.00)", Decimal("-45.00"), True),
        ("N/A", None, True),
        ("", None, True),
        ("NaN", None, False),
        ("Infinity", None, False),
        ("12.3.4", None, False),
    ],
)
def test_parse_decimal_edge_cases(
    raw: str, expected_val: Decimal | None, expected_ok: bool
) -> None:
    val, ok = parse_decimal(raw)
    assert ok is expected_ok
    assert val == expected_val


def test_normalizers_and_parse_iso_date() -> None:
    assert normalize_invoice_number("  inv-2026/001 # ") == "INV2026001"
    assert normalize_supplier_name("Acme & Sons, Ltd.") == "acme and sons"
    assert normalize_supplier_name("Delta Equipment GmbH") == "delta equipment"
    assert parse_iso_date("2026-11-03") == date(2026, 11, 3)
    assert parse_iso_date("2026-02-30") is None
    assert parse_iso_date("03/11/2026") is None


def test_coerce_llm_result_preserves_nulls_and_flags_bad_values() -> None:
    raw = LLMExtractionResult(
        document_type="receipt",
        invoice_number=None,
        invoice_date="31-02-2026",
        supplier_name="Corner Shop",
        customer_name=None,
        currency="ZZZ",
        subtotal="100.00",
        tax="oops",
        total="110.00",
        line_items=[
            LLMLineItem(description="Coffee", quantity="2", unit_price="abc", amount="50.00")
        ],
        evidence=ExtractionEvidence(total="TOTAL: 110.00"),
    )
    doc = coerce_llm_result(raw)
    assert doc.document_type == "receipt"
    assert doc.invoice_number is None
    assert doc.customer_name is None
    assert doc.currency is None  # invalid ISO 4217 rejected
    assert doc.invoice_date is None
    assert "invoice_date" in doc.uncertain_fields
    assert "tax" in doc.bad_numeric_fields
    assert "line_items[0].unit_price" in doc.bad_numeric_fields
    assert "line_items[0]" in doc.uncertain_fields


def test_google_genai_client_parse_text_json_non_retryable_and_embed_checks() -> None:
    class TextOnlyModels:
        def generate_content(self, **_kwargs):
            return SimpleNamespace(
                parsed=None,
                text='{"document_type":"invoice","invoice_number":"JSON-1","total":"50.00"}',
            )

    settings = Settings(
        API_KEY="test-secret-api-key",
        GEMINI_API_KEY="fake-key",
        GEMINI_MAX_RETRIES=2,
        GEMINI_REQUEST_DELAY_SECONDS=0.0,
    )
    c1 = GoogleGenAIClient(settings, sdk_client=SimpleNamespace(models=TextOnlyModels()))
    parsed = c1.extract_invoice("prompt")
    assert parsed.invoice_number == "JSON-1"
    assert parsed.total == "50.00"

    # Empty response payload fails cleanly
    class EmptyModels:
        def generate_content(self, **_kwargs):
            return SimpleNamespace(parsed=None, text="")

    c_empty = GoogleGenAIClient(settings, sdk_client=SimpleNamespace(models=EmptyModels()))
    with pytest.raises(ExtractionClientError):
        c_empty.extract_invoice("prompt")

    # Non-retryable error (e.g. ValueError / HTTP 400) does NOT retry
    calls = {"n": 0}

    class BadRequestModels:
        def generate_content(self, **_kwargs):
            calls["n"] += 1
            raise ValueError("bad request schema")

    c_bad = GoogleGenAIClient(settings, sdk_client=SimpleNamespace(models=BadRequestModels()))
    with pytest.raises(ExtractionClientError):
        c_bad.extract_invoice("prompt")
    assert calls["n"] == 1

    # embed_texts normalizes vectors and rejects wrong dimensions
    class GoodEmbedModels:
        def embed_content(self, **_kwargs):
            return SimpleNamespace(embeddings=[SimpleNamespace(values=[3.0, 4.0])])

    c_emb = GoogleGenAIClient(settings, sdk_client=SimpleNamespace(models=GoodEmbedModels()))
    vecs = c_emb.embed_texts(["hello"], output_dimensionality=2)
    assert math.isclose(vecs[0][0], 0.6, rel_tol=1e-6)
    assert math.isclose(vecs[0][1], 0.8, rel_tol=1e-6)

    with pytest.raises(ExtractionClientError):
        c_emb.embed_texts(["hello"], output_dimensionality=768)


def test_extract_document_prepends_vision_note_when_images_present() -> None:
    fake = FakeGenAIClient(
        response=LLMExtractionResult(document_type="invoice", invoice_number="V-1", total="10.00")
    )
    extract_document(
        "ocr text",
        fake,
        Path("app/prompts/extraction.md"),
        images=[(b"\x89PNGfake", "image/png")],
    )
    assert len(fake.calls) == 1
    assert fake.system_instructions[0] is not None
    assert "Page image(s) are attached" in fake.system_instructions[0]
    assert "Page image(s) are attached" not in fake.calls[0]
    assert fake.vision_calls == [1]


# ---------------------------------------------------------------------------
# 5. Validation gaps
# ---------------------------------------------------------------------------


def test_clean_receipt_without_invoice_number_or_customer_is_valid() -> None:
    rec = RecordSnapshot(
        id=uuid.uuid4(),
        original_filename="rcp.pdf",
        source_kind="pdf",
        document_type="receipt",
        invoice_number=None,
        invoice_date=date(2026, 11, 10),
        invoice_date_raw="2026-11-10",
        supplier_name="Corner Mart",
        customer_name=None,
        currency="BDT",
        subtotal=Decimal("100.00"),
        tax=Decimal("15.00"),
        total=Decimal("115.00"),
        line_items=(
            LineItemSnapshot(0, "Water", Decimal("1"), Decimal("100.00"), Decimal("100.00")),
        ),
        raw_text="CASH RECEIPT\nCorner Mart\nDate: 2026-11-10\nTk. 100.00\nTax: 15.00\nTotal: 115.00\n",
    )
    findings = validate_record(rec, today=date(2026, 12, 28))
    assert findings == []
    assert determine_needs_review(findings) is False


def test_validation_implausible_future_year_and_currency_symbol() -> None:
    rec = RecordSnapshot(
        id=uuid.uuid4(),
        original_filename="inv.pdf",
        source_kind="pdf",
        document_type="invoice",
        invoice_number="INV-1",
        invoice_date=date(2099, 1, 1),
        invoice_date_raw="2099-01-01",
        supplier_name="Acme",
        customer_name="Client",
        currency="BDT",
        subtotal=Decimal("100.00"),
        tax=Decimal("10.00"),
        discount=Decimal("5.00"),
        shipping=Decimal("15.00"),
        total=Decimal("120.00"),
        raw_text="Acme\nINV-1\n2099-01-01\nClient\nTk. 120.00\n100.00\n10.00\n5.00\n15.00",
    )
    assert check_total_math(rec) == []
    date_findings = check_invoice_date(rec, today=date(2026, 12, 28))
    assert len(date_findings) == 1
    assert date_findings[0].code == "IMPOSSIBLE_DATE"
    assert check_values_in_source_text(rec) == []


# ---------------------------------------------------------------------------
# 6. API & failure-scenario gaps
# ---------------------------------------------------------------------------


def test_api_search_hybrid_falls_back_to_keyword_when_embeddings_fail(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
    enqueued_jobs: list[tuple[uuid.UUID, uuid.UUID]],
) -> None:
    pdf_bytes = _make_pdf_bytes(
        [
            "INVOICE",
            "SolarTech Energy Ltd",
            "Invoice No: STE-901",
            "Date: 2026-10-12",
            "Bill To: Grid Corp",
            "Currency: USD",
            "Solar Inverter Unit 1 500.00 500.00",
            "Subtotal: 500.00",
            "Tax: 50.00",
            "Total: 550.00",
        ]
    )
    up = api_client.post(
        "/documents",
        headers=HEADERS,
        files={"file": ("solartech.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 202
    file_id, job_id = enqueued_jobs[-1]
    process_document(
        file_id,
        job_id,
        session=db_session,
        settings=test_settings,
        genai_client=FakeGenAIClient(),
        today=date(2026, 12, 28),
    )

    class FailingEmbedClient(FakeGenAIClient):
        def embed_texts(self, texts, **_kwargs):
            raise ExtractionClientError("Embedding API unavailable")

    from app.api.deps import get_genai_client

    api_client.app.dependency_overrides[get_genai_client] = lambda: FailingEmbedClient()
    resp = api_client.get("/search?q=Solar+Inverter&mode=hybrid", headers=HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert body["effective_mode"] == "keyword"
    assert body["total"] >= 1
    assert body["items"][0]["invoice_number"] == "STE-901"


def test_api_upload_enforces_max_files_limit(
    api_client: TestClient, test_settings: Settings
) -> None:
    test_settings.max_files_per_upload = 2
    pdf_bytes = _make_pdf_bytes(["INVOICE", "Total: 10.00"])
    resp = api_client.post(
        "/documents",
        headers=HEADERS,
        files=[
            ("files", ("a.pdf", pdf_bytes, "application/pdf")),
            ("files", ("b.pdf", pdf_bytes, "application/pdf")),
            ("files", ("c.pdf", pdf_bytes, "application/pdf")),
        ],
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "TOO_MANY_FILES"


def test_worker_handles_non_retryable_extraction_error_and_corrupt_xlsx_xls(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
    enqueued_jobs: list[tuple[uuid.UUID, uuid.UUID]],
    tmp_path: Path,
) -> None:
    # 1. Non-retryable extraction error on single-segment PDF -> failed / EXTRACTION_FAILED
    pdf_bytes = _make_pdf_bytes(["INVOICE", "Broken Extract Co", "Total: 10.00"])
    up = api_client.post(
        "/documents",
        headers=HEADERS,
        files={"file": ("extract_fail.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 202
    file_id, job_id = enqueued_jobs[-1]

    def always_fail(_prompt: str, images=None):
        raise ExtractionClientError("Permanent model error")

    doc = process_document(
        file_id,
        job_id,
        session=db_session,
        settings=test_settings,
        genai_client=FakeGenAIClient(response=always_fail),
    )
    assert doc.status == "failed"
    assert doc.error_code == "EXTRACTION_FAILED"

    # 2. Corrupt ZIP masquerading as XLSX
    bad_xlsx = tmp_path / "corrupt.xlsx"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<broken")
    bad_xlsx.write_bytes(buf.getvalue()[:40])
    with pytest.raises(SpreadsheetParseError) as exc_xlsx:
        extract_spreadsheet(bad_xlsx, "xlsx")
    assert exc_xlsx.value.code == "CORRUPT_FILE"

    # 3. Corrupt XLS bytes
    bad_xls = tmp_path / "corrupt.xls"
    bad_xls.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"garbage" * 10)
    with pytest.raises(SpreadsheetParseError) as exc_xls:
        extract_spreadsheet(bad_xls, "xls")
    assert exc_xls.value.code == "CORRUPT_FILE"


# ---------------------------------------------------------------------------
# 7. Bug-fix regression tests (negative discount, impossible date after
#    cross-check, and spreadsheet footer with "Total" in Invoice No column)
# ---------------------------------------------------------------------------


def test_negative_printed_discount_not_bad_number_or_total_mismatch(tmp_path: Path) -> None:
    """Bug 1: A discount printed as -50.00 must not cause BAD_NUMBER, TOTAL_MATH_MISMATCH, or VALUE_NOT_IN_SOURCE."""
    raw = LLMExtractionResult(
        document_type="invoice",
        invoice_number="INV-DISC-1",
        invoice_date="2026-10-10",
        invoice_date_raw="2026-10-10",
        supplier_name="Acme Supplies Ltd",
        customer_name="Client Corp",
        currency="USD",
        subtotal="1000.00",
        tax="100.00",
        discount="-50.00",
        shipping="25.00",
        total="1075.00",
        line_items=[
            LLMLineItem(description="Widget", quantity="10", unit_price="100.00", amount="1000.00")
        ],
    )
    extracted = coerce_llm_result(raw)
    assert extracted.discount == Decimal("50.00")

    raw_text = (
        "TAX INVOICE\nAcme Supplies Ltd\nInvoice No: INV-DISC-1\nDate: 2026-10-10\n"
        "Bill To: Client Corp\nCurrency: USD\nWidget 10 100.00 1000.00\n"
        "Subtotal: 1000.00\nDiscount: -50.00\nShipping: 25.00\nTax: 100.00\nGrand Total: 1075.00\n"
    )
    snap_coerced = RecordSnapshot(
        id=uuid.uuid4(),
        original_filename="disc.pdf",
        source_kind="pdf",
        document_type="invoice",
        invoice_number=extracted.invoice_number,
        invoice_date=extracted.invoice_date,
        invoice_date_raw=extracted.invoice_date_raw,
        supplier_name=extracted.supplier_name,
        customer_name=extracted.customer_name,
        currency=extracted.currency,
        subtotal=extracted.subtotal,
        tax=extracted.tax,
        discount=extracted.discount,
        shipping=extracted.shipping,
        total=extracted.total,
        line_items=(
            LineItemSnapshot(0, "Widget", Decimal("10"), Decimal("100.00"), Decimal("1000.00")),
        ),
        raw_text=raw_text,
    )
    findings = validate_record(snap_coerced, today=date(2026, 12, 28))
    assert findings == []
    assert determine_needs_review(findings) is False

    # Direct validation of an un-normalized negative discount must also pass cleanly
    snap_neg = RecordSnapshot(
        id=uuid.uuid4(),
        original_filename="disc_raw.pdf",
        source_kind="pdf",
        document_type="invoice",
        invoice_number="INV-DISC-1",
        invoice_date=date(2026, 10, 10),
        invoice_date_raw="2026-10-10",
        supplier_name="Acme Supplies Ltd",
        customer_name="Client Corp",
        currency="USD",
        subtotal=Decimal("1000.00"),
        tax=Decimal("100.00"),
        discount=Decimal("-50.00"),
        shipping=Decimal("25.00"),
        total=Decimal("1075.00"),
        raw_text=raw_text,
    )
    assert validate_record(snap_neg, today=date(2026, 12, 28)) == []

    # Spreadsheet ledger with negative discount column also normalizes to positive magnitude
    csv_path = tmp_path / "disc_ledger.csv"
    csv_path.write_text(
        "Invoice No,Date,Supplier,Customer,Subtotal,Discount,Tax,Total,Currency\n"
        "INV-D2,2026-10-10,Acme Ltd,Client Corp,1000.00,-50.00,100.00,1050.00,USD\n",
        encoding="utf-8",
    )
    parsed_csv = extract_spreadsheet(csv_path, "csv")
    assert parsed_csv.records[0].extracted is not None
    assert parsed_csv.records[0].extracted.discount == Decimal("50.00")


def test_impossible_date_validation_error_persists_after_crosscheck(
    db_session: Session,
) -> None:
    """Bug 2: Impossible date validation errors must survive subsequent cross-check updates in the same session."""
    from app.models import SourceFile, ValidationIssue
    from app.validation.service import validate_and_crosscheck_source_file

    sf1 = SourceFile(
        id=uuid.uuid4(),
        original_filename="bad_date.pdf",
        stored_path="bad_date.pdf",
        mime_type="application/pdf",
        file_ext="pdf",
        source_kind="pdf",
        sha256="1" * 64,
        size_bytes=100,
        status="validating",
    )
    rec1 = Record(
        id=uuid.uuid4(),
        source_file_id=sf1.id,
        segment_index=0,
        source_kind="pdf",
        document_type="invoice",
        extraction_status="extracted",
        invoice_number="INV-BAD-DATE",
        invoice_date=None,
        invoice_date_raw="2026-02-30",
        supplier_name="Acme Corp",
        customer_name="Buyer Inc",
        currency="USD",
        subtotal=Decimal("100.00"),
        tax=Decimal("10.00"),
        total=Decimal("110.00"),
        raw_text="Acme Corp INV-BAD-DATE 2026-02-30 Buyer Inc USD 100.00 10.00 110.00",
    )
    db_session.add_all([sf1, rec1])
    db_session.commit()

    validate_and_crosscheck_source_file(db_session, sf1, today=date(2026, 12, 28))
    db_session.commit()

    # Process a second (spreadsheet) file in the same session, triggering relational issue sync on rec1
    sf2 = SourceFile(
        id=uuid.uuid4(),
        original_filename="register.xlsx",
        stored_path="register.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        file_ext="xlsx",
        source_kind="spreadsheet",
        sha256="2" * 64,
        size_bytes=100,
        status="validating",
    )
    rec2 = Record(
        id=uuid.uuid4(),
        source_file_id=sf2.id,
        segment_index=0,
        source_kind="spreadsheet",
        document_type="invoice",
        extraction_status="extracted",
        invoice_number="INV-OTHER",
        invoice_date=date(2026, 11, 1),
        invoice_date_raw="2026-11-01",
        supplier_name="Other Vendor",
        customer_name="Buyer Inc",
        currency="USD",
        subtotal=Decimal("50.00"),
        tax=Decimal("5.00"),
        total=Decimal("55.00"),
        raw_text="Other Vendor INV-OTHER 2026-11-01 Buyer Inc USD 50.00 5.00 55.00",
    )
    db_session.add_all([sf2, rec2])
    db_session.commit()

    validate_and_crosscheck_source_file(db_session, sf2, today=date(2026, 12, 28))
    db_session.commit()

    # Unrelated spreadsheet sf2 must not mark rec1 as UNMATCHED_RECORD
    codes_after_unrelated = {
        i.code
        for i in db_session.scalars(
            select(ValidationIssue).where(ValidationIssue.record_id == rec1.id)
        ).all()
    }
    assert "IMPOSSIBLE_DATE" in codes_after_unrelated
    assert "MISSING_REQUIRED_FIELD" in codes_after_unrelated
    assert "UNMATCHED_RECORD" not in codes_after_unrelated

    # Process a matching spreadsheet with a total discrepancy to trigger relational issue sync on rec1
    sf3 = SourceFile(
        id=uuid.uuid4(),
        original_filename="acme_register.xlsx",
        stored_path="acme_register.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        file_ext="xlsx",
        source_kind="spreadsheet",
        sha256="3" * 64,
        size_bytes=100,
        status="validating",
    )
    rec3 = Record(
        id=uuid.uuid4(),
        source_file_id=sf3.id,
        segment_index=0,
        source_kind="spreadsheet",
        document_type="invoice",
        extraction_status="extracted",
        invoice_number="INV-BAD-DATE",
        norm_invoice_number="INVBADDATE",
        invoice_date=date(2026, 11, 1),
        invoice_date_raw="2026-11-01",
        supplier_name="Acme Corp",
        norm_supplier_name="acme",
        customer_name="Buyer Inc",
        currency="USD",
        subtotal=Decimal("100.00"),
        tax=Decimal("20.00"),
        total=Decimal("120.00"),
        raw_text="Acme Corp INV-BAD-DATE 2026-11-01 Buyer Inc USD 100.00 20.00 120.00",
    )
    rec1.norm_invoice_number = "INVBADDATE"
    rec1.norm_supplier_name = "acme"
    db_session.add_all([sf3, rec3])
    db_session.commit()

    validate_and_crosscheck_source_file(db_session, sf3, today=date(2026, 12, 28))
    db_session.commit()

    db_codes = {
        i.code
        for i in db_session.scalars(
            select(ValidationIssue).where(ValidationIssue.record_id == rec1.id)
        ).all()
    }
    assert "IMPOSSIBLE_DATE" in db_codes
    assert "MISSING_REQUIRED_FIELD" in db_codes
    assert "CROSSCHECK_MISMATCH" in db_codes
    assert "UNMATCHED_RECORD" not in db_codes
    assert {i.code for i in rec1.validation_issues} == db_codes


def test_spreadsheet_footer_with_total_in_invoice_number_column_is_skipped(
    tmp_path: Path,
) -> None:
    """Bug 3: Summary footer rows placing 'Total' or 'Grand Total:' in the Invoice No column must be skipped."""
    csv_path = tmp_path / "footer_in_inv_col.csv"
    csv_path.write_text(
        "Invoice No,Date,Supplier,Total,Currency\n"
        "INV-1,2026-10-01,Acme Corp,100.00,USD\n"
        "INV-2,2026-10-02,Acme Corp,150.00,USD\n"
        "Total,,,250.00,\n"
        "Grand Total:,,,250.00,USD\n",
        encoding="utf-8",
    )
    parsed = extract_spreadsheet(csv_path, "csv")
    assert len(parsed.records) == 2
    assert [r.extracted.invoice_number for r in parsed.records if r.extracted] == ["INV-1", "INV-2"]

    # Real invoice row whose supplier is named "Total" with a valid invoice number must NOT be skipped
    real_vendor_csv = tmp_path / "real_total_supplier.csv"
    real_vendor_csv.write_text(
        "Supplier,Invoice No,Date,Total,Currency\n"
        "Total,INV-99,2026-10-05,300.00,EUR\n",
        encoding="utf-8",
    )
    parsed_real = extract_spreadsheet(real_vendor_csv, "csv")
    assert len(parsed_real.records) == 1
    assert parsed_real.records[0].extracted is not None
    assert parsed_real.records[0].extracted.invoice_number == "INV-99"

