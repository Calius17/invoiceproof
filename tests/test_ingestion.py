"""Comprehensive offline tests for multi-format ingestion, OCR, spreadsheets, splitting, and limits.

Tests never call the real Gemini API; they inject FakeGenAIClient or mock SDK calls.
"""

from __future__ import annotations

import io
import json
import uuid
import zipfile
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
from app.extraction.client import ExtractionClientError, FakeGenAIClient, GoogleGenAIClient
from app.models import FileUnit, ProcessingJob, Record, SourceFile, ValidationIssue
from app.parsing.ocr import ImageParseError, extract_image_file
from app.parsing.pdf import PDFParseError, extract_pdf_pages
from app.parsing.splitter import PageInput, split_pages_into_segments
from app.parsing.spreadsheet import SpreadsheetParseError, extract_spreadsheet
from app.schemas import LLMExtractionResult
from app.worker.tasks import process_document
from tests.conftest import TEST_API_KEY

SAMPLES_DIR = Path("samples")
EXPECTED_TRUTH = json.loads((SAMPLES_DIR / "expected.json").read_text(encoding="utf-8"))
HEADERS = {"X-API-Key": TEST_API_KEY}


def _upload_and_process(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
    file_path: Path,
    *,
    genai_client: FakeGenAIClient | None = None,
    force: bool = False,
) -> tuple[dict, dict, dict]:
    """Helper to upload a sample file, run worker synchronously with FakeGenAIClient, and fetch status/result."""
    url = "/documents?force=true" if force else "/documents"
    with file_path.open("rb") as f:
        upload_resp = api_client.post(
            url,
            headers=HEADERS,
            files={"file": (file_path.name, f, "application/octet-stream")},
        )
    assert upload_resp.status_code == 202, upload_resp.text
    up = upload_resp.json()
    doc_id = uuid.UUID(up["id"])
    job_id = uuid.UUID(up["job_id"])

    if not up["deduplicated"]:
        process_document(
            doc_id,
            job_id,
            session=db_session,
            settings=test_settings,
            genai_client=genai_client or FakeGenAIClient(),
        )

    status_resp = api_client.get(f"/documents/{doc_id}", headers=HEADERS)
    assert status_resp.status_code == 200
    result_resp = api_client.get(f"/documents/{doc_id}/result", headers=HEADERS)
    assert result_resp.status_code == 200
    return up, status_resp.json(), result_resp.json()


# ---------------------------------------------------------------------------
# 1. File signature, size, page count, and archive expansion limits
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "payload"),
    [
        ("fake.jpg", b"%PDF-1.7 not a jpeg"),
        ("fake.png", b"MZ\x90\x00not a png"),
        ("fake.tiff", b"GIF89a not a tiff"),
        ("fake.xlsx", b"not a zip archive at all"),
        ("fake.xls", b"PK\x03\x04this is zip not ole2"),
        ("fake.csv", b"MZ\x00\x01binary executable"),
    ],
)
def test_rejects_mismatched_file_signatures(
    api_client: TestClient,
    filename: str,
    payload: bytes,
) -> None:
    resp = api_client.post(
        "/documents",
        headers=HEADERS,
        files={"file": (filename, payload, "application/octet-stream")},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "UNSUPPORTED_FILE_TYPE"


def test_rejects_oversized_upload(api_client: TestClient, test_settings: Settings) -> None:
    # Lower max_upload_mb to 1 MB for this test
    test_settings.max_upload_mb = 1
    big_pdf = b"%PDF-1.7\n" + (b"A" * (1024 * 1024 + 100))
    resp = api_client.post(
        "/documents",
        headers=HEADERS,
        files={"file": ("huge.pdf", big_pdf, "application/pdf")},
    )
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_rejects_xlsx_archive_expansion_bomb(
    api_client: TestClient,
    test_settings: Settings,
) -> None:
    # Create a valid ZIP containing [Content_Types].xml plus a highly compressible 3 MB XML entry
    test_settings.max_archive_uncompressed_mb = 2
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/sheet1.xml", "A" * (3 * 1024 * 1024))
    bomb_bytes = buf.getvalue()

    resp = api_client.post(
        "/documents",
        headers=HEADERS,
        files={"file": ("bomb.xlsx", bomb_bytes, "application/octet-stream")},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "ARCHIVE_LIMIT_EXCEEDED"


def test_rejects_pdf_exceeding_page_count_limit() -> None:
    with pytest.raises(PDFParseError) as exc_info:
        extract_pdf_pages(SAMPLES_DIR / "05_three_invoices.pdf", max_pages=2)
    assert exc_info.value.code == "TOO_MANY_PAGES"


def test_rejects_tiff_exceeding_page_count_limit() -> None:
    with pytest.raises(ImageParseError) as exc_info:
        extract_image_file(SAMPLES_DIR / "09_two_page.tiff", max_pages=1)
    assert exc_info.value.code == "TOO_MANY_PAGES"


# ---------------------------------------------------------------------------
# 2. Multi-file upload & SHA-256 duplicate detection
# ---------------------------------------------------------------------------


def test_multifile_upload_mixed_valid_and_invalid(
    api_client: TestClient,
) -> None:
    f1 = (SAMPLES_DIR / "01_invoice_clean.pdf").read_bytes()
    f2 = (SAMPLES_DIR / "12_register.csv").read_bytes()
    f3 = (SAMPLES_DIR / "14_renamed_program.pdf").read_bytes()
    f4 = (SAMPLES_DIR / "15_empty.csv").read_bytes()

    resp = api_client.post(
        "/documents",
        headers=HEADERS,
        files=[
            ("files", ("01_invoice_clean.pdf", f1, "application/pdf")),
            ("files", ("12_register.csv", f2, "text/csv")),
            ("files", ("14_renamed_program.pdf", f3, "application/pdf")),
            ("files", ("15_empty.csv", f4, "text/csv")),
        ],
    )
    assert resp.status_code == 202
    docs = resp.json()["documents"]
    assert len(docs) == 4
    assert docs[0]["status"] == "queued"
    assert docs[0]["source_kind"] == "pdf"
    assert docs[1]["status"] == "queued"
    assert docs[1]["source_kind"] == "spreadsheet"
    assert docs[2]["status"] == "failed"
    assert docs[2]["error_code"] == "UNSUPPORTED_FILE_TYPE"
    assert docs[3]["status"] == "failed"
    assert docs[3]["error_code"] == "EMPTY_FILE"


def test_sha256_duplicate_detection_on_identical_sample_bytes(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
) -> None:
    up1, st1, _ = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "01_invoice_clean.pdf",
    )
    assert up1["deduplicated"] is False
    assert st1["status"] == "completed"

    # 04_invoice_duplicate.pdf has identical bytes to 01_invoice_clean.pdf
    up2, _, _ = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "04_invoice_duplicate.pdf",
    )
    assert up2["deduplicated"] is True
    assert up2["id"] == up1["id"]

    # force=true bypasses SHA-256 deduplication
    up3, st3, _ = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "04_invoice_duplicate.pdf",
        force=True,
    )
    assert up3["deduplicated"] is False
    assert up3["id"] != up1["id"]
    assert st3["status"] == "completed"


# ---------------------------------------------------------------------------
# 3. Multi-invoice PDF & Multi-frame TIFF splitting + progress tracking
# ---------------------------------------------------------------------------


def test_multi_invoice_pdf_splits_into_three_records(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
) -> None:
    _up, status_body, result_body = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "05_three_invoices.pdf",
    )
    expected_docs = EXPECTED_TRUTH["05_three_invoices.pdf"]["documents"]

    assert status_body["status"] == "completed"
    assert status_body["total_units"] == 3
    assert status_body["processed_units"] == 3
    assert status_body["record_count"] == 3

    records = result_body["records"]
    assert len(records) == 3
    for idx, (rec, exp) in enumerate(zip(records, expected_docs, strict=True), start=1):
        assert rec["page_start"] == idx
        assert rec["page_end"] == idx
        assert rec["invoice_number"] == exp["invoice_number"]
        assert rec["supplier_name"] == exp["supplier_name"]
        assert rec["subtotal"] == exp["subtotal"]
        assert rec["tax"] == exp["tax"]
        assert rec["total"] == exp["total"]


def test_splitter_merges_repeated_invoice_number_and_drops_blank_pages() -> None:
    pages = [
        PageInput(1, "TAX INVOICE\nAcme Ltd\nInvoice No: INV-100\nItem A 100.00"),
        PageInput(2, "Invoice No: INV-100\nContinued\nTotal: 100.00"),
        PageInput(3, "   \n  "),  # blank separator
        PageInput(4, "CASH RECEIPT\nCorner Shop\nReceipt No: R-200\nTotal: 50.00"),
    ]
    segments = split_pages_into_segments(pages)
    assert len(segments) == 2
    assert (segments[0].page_start, segments[0].page_end) == (1, 2)
    assert (segments[1].page_start, segments[1].page_end) == (4, 4)


# ---------------------------------------------------------------------------
# 4. OCR: Scanned PDF, JPG receipt, PNG scan, Multi-frame TIFF, Vision fallback
# ---------------------------------------------------------------------------


def test_scanned_pdf_uses_pypdfium2_and_tesseract_ocr(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
) -> None:
    up, status_body, result_body = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "08_scanned_only.pdf",
    )
    expected = EXPECTED_TRUTH["08_scanned_only.pdf"]["documents"][0]

    assert status_body["status"] == "completed"
    assert status_body["total_units"] == 1
    assert status_body["processed_units"] == 1

    unit = db_session.scalar(
        select(FileUnit).where(FileUnit.source_file_id == uuid.UUID(up["id"]))
    )
    assert unit is not None
    assert unit.extraction_method == "ocr_tesseract"
    assert unit.ocr_confidence is not None

    rec = result_body["result"]
    assert rec["invoice_number"] == expected["invoice_number"]
    assert rec["supplier_name"] == expected["supplier_name"]
    assert rec["total"] == expected["total"]


def test_jpg_receipt_and_png_scan_and_multiframe_tiff_ocr(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
) -> None:
    # 06_receipt_photo.jpg
    _up_jpg, st_jpg, res_jpg = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "06_receipt_photo.jpg",
    )
    exp_jpg = EXPECTED_TRUTH["06_receipt_photo.jpg"]["documents"][0]
    assert st_jpg["status"] == "completed"
    assert res_jpg["result"]["document_type"] == "receipt"
    assert res_jpg["result"]["invoice_number"] == exp_jpg["invoice_number"]
    assert res_jpg["result"]["customer_name"] is None
    assert res_jpg["result"]["total"] == exp_jpg["total"]

    # 07_invoice_scan.png
    _up_png, st_png, res_png = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "07_invoice_scan.png",
    )
    exp_png = EXPECTED_TRUTH["07_invoice_scan.png"]["documents"][0]
    assert st_png["status"] == "completed"
    assert res_png["result"]["invoice_number"] == exp_png["invoice_number"]
    assert res_png["result"]["supplier_name"] == exp_png["supplier_name"]

    # 09_two_page.tiff -> 2 separate invoices
    _up_tif, st_tif, res_tif = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "09_two_page.tiff",
    )
    exp_tif = EXPECTED_TRUTH["09_two_page.tiff"]["documents"]
    assert st_tif["status"] == "completed"
    assert st_tif["total_units"] == 2
    assert st_tif["processed_units"] == 2
    assert len(res_tif["records"]) == 2
    assert res_tif["records"][0]["invoice_number"] == exp_tif[0]["invoice_number"]
    assert res_tif["records"][1]["invoice_number"] == exp_tif[1]["invoice_number"]


def test_low_confidence_ocr_triggers_gemini_vision_fallback_and_respects_job_cap(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
    tmp_path: Path,
) -> None:
    # Create a heavily degraded low-contrast image that yields sparse/low-confidence OCR
    degraded = Image.new("L", (400, 180), 220)
    draw = ImageDraw.Draw(degraded)
    draw.line([(20, 40), (380, 40)], fill=200, width=2)
    draw.text((30, 60), "???", fill=205)
    img_path = tmp_path / "poor_scan.png"
    degraded.save(img_path)

    fake_client = FakeGenAIClient(
        response=LLMExtractionResult(
            document_type="invoice",
            invoice_number="POS-1017",
            supplier_name="Padma Office Supplies Ltd",
            subtotal="14750.00",
            tax="2212.50",
            total="16962.50",
            currency="BDT",
        )
    )

    test_settings.vision_max_pages_per_job = 5
    _up, st, res = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        img_path,
        genai_client=fake_client,
    )
    assert st["status"] == "completed"
    assert len(fake_client.vision_calls) == 1
    assert fake_client.vision_calls[0] == 1
    assert res["result"]["extraction_mode"] == "gemini_vision"
    assert res["result"]["subtotal"] == "14750.00"

    # Now set vision_max_pages_per_job = 0 -> must NOT call vision, and must flag LOW_OCR_CONFIDENCE
    fake_client_capped = FakeGenAIClient(
        response=LLMExtractionResult(
            document_type="invoice",
            invoice_number="POS-1017",
            total="16962.50",
            currency="BDT",
        )
    )
    test_settings.vision_max_pages_per_job = 0
    up_cap, st_cap, res_cap = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        img_path,
        genai_client=fake_client_capped,
        force=True,
    )
    assert st_cap["status"] == "completed"
    assert len(fake_client_capped.vision_calls) == 0
    assert res_cap["result"]["extraction_mode"] == "gemini_text"
    assert res_cap["result"]["needs_review"] is True

    rec_id = uuid.UUID(res_cap["result"]["id"])
    issues = db_session.scalars(
        select(ValidationIssue).where(ValidationIssue.record_id == rec_id)
    ).all()
    assert any(issue.code == "LOW_OCR_CONFIDENCE" for issue in issues)


def test_google_genai_client_uses_env_vision_model_and_sends_image_parts() -> None:
    captured: dict = {}

    class FakeModels:
        def generate_content(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                parsed=LLMExtractionResult(
                    document_type="invoice",
                    invoice_number="POS-1017",
                    subtotal="14750.00",
                    total="16962.50",
                    currency="BDT",
                ),
                text=None,
            )

    settings = Settings(
        API_KEY="test-secret-api-key",
        GEMINI_API_KEY="fake-key",
        GEMINI_MODEL="gemini-text-env-model",
        GEMINI_VISION_MODEL="gemini-vision-env-model",
        GEMINI_REQUEST_DELAY_SECONDS=0.0,
    )
    client = GoogleGenAIClient(settings, sdk_client=SimpleNamespace(models=FakeModels()))
    res = client.extract_invoice("extract this", images=[(b"\x89PNGfake", "image/png")])

    assert res.subtotal == "14750.00"
    assert captured["model"] == "gemini-vision-env-model"
    assert isinstance(captured["contents"], list)
    assert len(captured["contents"]) == 2


# ---------------------------------------------------------------------------
# 5. Spreadsheets: XLSX (multi-sheet), XLS, CSV, and template sheet
# ---------------------------------------------------------------------------


def test_xlsx_multisheet_keeps_sheet_and_row_numbers_with_zero_llm_calls(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
) -> None:
    fake_client = FakeGenAIClient()
    _up, st, res = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "10_register.xlsx",
        genai_client=fake_client,
    )
    expected_docs = EXPECTED_TRUTH["10_register.xlsx"]["documents"]

    assert st["status"] == "completed"
    assert st["total_units"] == 2  # Two sheets: "November" and "Late entries"
    assert st["processed_units"] == 2
    assert len(fake_client.calls) == 0  # Deterministic ledger mapping uses 0 LLM calls
    assert len(res["records"]) == 4

    assert [(r["sheet_name"], r["row_number"]) for r in res["records"]] == [
        ("November", 2),
        ("November", 3),
        ("November", 4),
        ("Late entries", 2),
    ]
    for rec, exp in zip(res["records"], expected_docs, strict=True):
        assert rec["extraction_mode"] == "spreadsheet_map"
        assert rec["invoice_number"] == exp["invoice_number"]
        assert rec["invoice_date"] == exp["invoice_date"]
        assert rec["supplier_name"] == exp["supplier_name"]
        assert rec["customer_name"] == exp["customer_name"]
        assert rec["subtotal"] == exp["subtotal"]
        assert rec["tax"] == exp["tax"]
        assert rec["total"] == exp["total"]
        assert rec["currency"] == exp["currency"]


def test_xls_and_csv_parsing_against_expected_json(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
) -> None:
    # 11_legacy_register.xls
    _up_xls, st_xls, res_xls = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "11_legacy_register.xls",
    )
    exp_xls = EXPECTED_TRUTH["11_legacy_register.xls"]["documents"]
    assert st_xls["status"] == "completed"
    assert len(res_xls["records"]) == 2
    assert res_xls["records"][0]["sheet_name"] == "Register"
    assert res_xls["records"][0]["row_number"] == 2
    assert res_xls["records"][1]["row_number"] == 3
    for rec, exp in zip(res_xls["records"], exp_xls, strict=True):
        assert rec["invoice_number"] == exp["invoice_number"]
        assert rec["subtotal"] == exp["subtotal"]
        assert rec["tax"] == exp["tax"]
        assert rec["total"] == exp["total"]

    # 12_register.csv
    _up_csv, st_csv, res_csv = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "12_register.csv",
    )
    exp_csv = EXPECTED_TRUTH["12_register.csv"]["documents"]
    assert st_csv["status"] == "completed"
    assert len(res_csv["records"]) == 2
    assert res_csv["records"][0]["sheet_name"] == "CSV"
    assert res_csv["records"][0]["row_number"] == 2
    assert res_csv["records"][1]["row_number"] == 3
    for rec, exp in zip(res_csv["records"], exp_csv, strict=True):
        assert rec["invoice_number"] == exp["invoice_number"]
        assert rec["subtotal"] == exp["subtotal"]
        assert rec["tax"] == exp["tax"]
        assert rec["total"] == exp["total"]


def test_csv_preserves_leading_zeros_and_template_xlsx_uses_gemini(
    tmp_path: Path,
) -> None:
    csv_path = tmp_path / "leading_zeros.csv"
    csv_path.write_text(
        "Invoice No,Date,Supplier,Total,Currency\n00142,2026-11-01,Acme Corp,19.99,USD\n",
        encoding="utf-8",
    )
    parsed_csv = extract_spreadsheet(csv_path, "csv")
    assert len(parsed_csv.records) == 1
    assert parsed_csv.records[0].extracted is not None
    assert parsed_csv.records[0].extracted.invoice_number == "00142"
    assert parsed_csv.records[0].extracted.total == Decimal("19.99")

    # Visual single-invoice template sheet (<3 ledger headers) falls back to gemini_text mode
    xlsx_path = tmp_path / "template.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "InvoiceTemplate"
    ws.append(["TAX INVOICE"])
    ws.append(["Invoice No: TPL-900"])
    ws.append(["Total: 500.00"])
    wb.save(xlsx_path)

    parsed_tpl = extract_spreadsheet(xlsx_path, "xlsx")
    assert len(parsed_tpl.records) == 1
    assert parsed_tpl.records[0].mode == "gemini_text"
    assert parsed_tpl.records[0].sheet_name == "InvoiceTemplate"


# ---------------------------------------------------------------------------
# 6. Corrupted files & partial-segment failure handling
# ---------------------------------------------------------------------------


def test_corrupted_image_and_empty_spreadsheet_fail_cleanly(tmp_path: Path) -> None:
    bad_png = tmp_path / "broken.png"
    bad_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"corrupted payload")
    with pytest.raises(ImageParseError) as img_exc:
        extract_image_file(bad_png)
    assert img_exc.value.code == "CORRUPT_FILE"

    with pytest.raises(SpreadsheetParseError) as csv_exc:
        extract_spreadsheet(SAMPLES_DIR / "15_empty.csv", "csv")
    assert csv_exc.value.code == "EMPTY_FILE"


def test_bad_segment_in_multi_invoice_pdf_produces_partial_failed(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
) -> None:
    calls = {"n": 0}
    default_fake = FakeGenAIClient()

    def fail_second_segment(prompt: str, images=None) -> LLMExtractionResult:
        calls["n"] += 1
        if calls["n"] == 2:
            raise ExtractionClientError("Simulated bad segment extraction failure")
        return default_fake.extract_invoice(prompt, images=images)

    _up, st, res = _upload_and_process(
        api_client,
        db_session,
        test_settings,
        SAMPLES_DIR / "05_three_invoices.pdf",
        genai_client=FakeGenAIClient(response=fail_second_segment),
    )
    assert st["status"] == "partial_failed"
    assert len(res["records"]) == 3
    assert res["records"][0]["extraction_status"] == "extracted"
    assert res["records"][1]["extraction_status"] == "failed"
    assert res["records"][1]["needs_review"] is True
    assert res["records"][2]["extraction_status"] == "extracted"
