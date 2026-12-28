"""Table-driven pure duplicate & cross-check tests + full samples/ planted-issue integration test.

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
from app.models import CrossCheck, ProcessingEvent, ValidationIssue
from app.schemas import LLMExtractionResult
from app.validation import (
    RecordSnapshot,
    check_duplicate_invoices,
    check_likely_duplicates,
    compare_records,
    crosscheck_findings_to_issues,
    crosscheck_pdf_to_pdf,
    crosscheck_pdf_to_spreadsheets,
    crosscheck_records,
    invoice_numbers_match,
    supplier_compatible,
)
from app.worker.tasks import process_document
from tests.conftest import TEST_API_KEY

SAMPLES_DIR = Path("samples")
HEADERS = {"X-API-Key": TEST_API_KEY}


def _snap(**overrides) -> RecordSnapshot:
    base = dict(
        id=uuid.uuid4(),
        original_filename="doc.pdf",
        source_kind="pdf",
        document_type="invoice",
        invoice_number="POS-1001",
        invoice_date=date(2026, 11, 3),
        supplier_name="Padma Office Supplies Ltd",
        customer_name="Demo Care Services Ltd",
        currency="BDT",
        subtotal=Decimal("3770.00"),
        tax=Decimal("565.50"),
        total=Decimal("4335.50"),
    )
    base.update(overrides)
    return RecordSnapshot(**base)


# ---------------------------------------------------------------------------
# 1. Normalized matching helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("POS1001", "POS1001", True),
        ("00042", "42", True),
        ("0000", "0", True),
        ("POS1001", "POS1002", False),
        (None, "POS1001", False),
    ],
)
def test_invoice_numbers_match_table(a: str | None, b: str | None, expected: bool) -> None:
    assert invoice_numbers_match(a, b) is expected


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("padma office supplies", "padma office supplies", True),
        ("acme industrial", "acme industrial supplies", True),
        ("padma office supplie", "padma office supplies", True),
        ("padma office supplies", "meghna medical traders", False),
        (None, "padma office supplies", False),
    ],
)
def test_supplier_compatible_table(a: str | None, b: str | None, expected: bool) -> None:
    assert supplier_compatible(a, b) is expected


# ---------------------------------------------------------------------------
# 2. Duplicate invoice (supplier + number) & Likely duplicate (supplier + date + total)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("other_overrides", "expect_dup"),
    [
        ({"invoice_number": "POS-1001", "supplier_name": "Padma Office Supplies Limited"}, True),
        ({"invoice_number": "POS/1001", "supplier_name": "PADMA OFFICE SUPPLIES"}, True),
        ({"invoice_number": "POS-1002"}, False),
        ({"supplier_name": "Meghna Medical Traders"}, False),
        ({"source_kind": "spreadsheet"}, False),  # PDF vs spreadsheet is cross-check, not duplicate
    ],
)
def test_duplicate_invoice_table(other_overrides: dict, expect_dup: bool) -> None:
    rec = _snap()
    other = _snap(**other_overrides)
    findings = check_duplicate_invoices(rec, [rec, other])
    assert bool(findings) is expect_dup
    if expect_dup:
        assert findings[0].code == "DUPLICATE_INVOICE"
        assert findings[0].severity == "error"
        assert findings[0].field == "invoice_number"
        assert findings[0].related_record_id == other.id


@pytest.mark.parametrize(
    ("other_overrides", "expect_likely"),
    [
        # Different invoice number (or receipt missing number) with same supplier + date + total
        ({"invoice_number": "POS-100I"}, True),
        ({"invoice_number": None, "document_type": "receipt"}, True),
        ({"invoice_number": None, "total": Decimal("4335.52")}, True),  # within 0.02
        ({"invoice_number": None, "total": Decimal("4335.55")}, False),
        # Exact duplicate is NOT double-flagged as likely duplicate
        ({"invoice_number": "POS-1001"}, False),
        ({"invoice_number": None, "invoice_date": date(2026, 11, 4)}, False),
        ({"invoice_number": None, "currency": "USD"}, False),
        ({"invoice_number": None, "source_kind": "spreadsheet"}, False),
    ],
)
def test_likely_duplicate_table(other_overrides: dict, expect_likely: bool) -> None:
    rec = _snap()
    other = _snap(**other_overrides)
    findings = check_likely_duplicates(rec, [rec, other])
    assert bool(findings) is expect_likely
    if expect_likely:
        assert findings[0].code == "LIKELY_DUPLICATE"
        assert findings[0].severity == "warning"
        assert findings[0].field == "total"
        assert findings[0].related_record_id == other.id


# ---------------------------------------------------------------------------
# 3. Pure PDF-to-PDF and PDF-to-Spreadsheet cross-checking
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pdf_b_overrides", "expected_outcome", "expected_diff_fields"),
    [
        ({}, "duplicate", []),
        ({"total": Decimal("4400.00")}, "discrepancy", ["total"]),
        (
            {"subtotal": Decimal("3800.00"), "tax": Decimal("600.00"), "total": Decimal("4400.00")},
            "discrepancy",
            ["subtotal", "tax", "total"],
        ),
        ({"invoice_date": date(2026, 11, 5), "currency": "USD"}, "discrepancy", ["currency", "invoice_date"]),
    ],
)
def test_crosscheck_pdf_to_pdf_table(
    pdf_b_overrides: dict,
    expected_outcome: str,
    expected_diff_fields: list[str],
) -> None:
    a = _snap(original_filename="a.pdf")
    b = _snap(original_filename="b.pdf", **pdf_b_overrides)
    findings = crosscheck_pdf_to_pdf([a, b])
    assert len(findings) == 1
    assert findings[0].check_kind == "pdf_to_pdf"
    assert findings[0].outcome == expected_outcome
    assert sorted(findings[0].diff.keys()) == sorted(expected_diff_fields)


def test_crosscheck_pdf_to_spreadsheets_reports_matches_diffs_and_unmatched() -> None:
    pdf_match = _snap(original_filename="05.pdf", invoice_number="STD-301", supplier_name="Surma Tech Distribution", total=Decimal("20240.00"), subtotal=Decimal("17600.00"), tax=Decimal("2640.00"))
    pdf_diff = _snap(original_filename="01.pdf", invoice_number="POS-1001", supplier_name="Padma Office Supplies Ltd", total=Decimal("4335.50"))
    pdf_unmatched = _snap(original_filename="08.pdf", invoice_number="MMT-2077", supplier_name="Meghna Medical Traders", total=Decimal("35880.00"))

    row_match = _snap(original_filename="10.xlsx", source_kind="spreadsheet", sheet_name="November", row_number=3, invoice_number="STD-301", supplier_name="Surma Tech Distribution", total=Decimal("20240.00"), subtotal=Decimal("17600.00"), tax=Decimal("2640.00"))
    row_diff = _snap(original_filename="10.xlsx", source_kind="spreadsheet", sheet_name="November", row_number=2, invoice_number="POS-1001", supplier_name="Padma Office Supplies Ltd.", total=Decimal("4235.50"))
    row_unmatched = _snap(original_filename="10.xlsx", source_kind="spreadsheet", sheet_name="Late entries", row_number=2, invoice_number="POS-1099", supplier_name="Padma Office Supplies Ltd", total=Decimal("6003.00"))

    findings, unmatched_docs, unmatched_sheets = crosscheck_pdf_to_spreadsheets(
        [pdf_match, pdf_diff, pdf_unmatched],
        [row_match, row_diff, row_unmatched],
    )
    assert len(findings) == 2
    by_pair = {(f.source_record_id, f.target_record_id): f for f in findings}
    assert by_pair[(pdf_match.id, row_match.id)].outcome == "matched"
    assert by_pair[(pdf_match.id, row_match.id)].diff == {}
    assert by_pair[(pdf_diff.id, row_diff.id)].outcome == "discrepancy"
    assert "total" in by_pair[(pdf_diff.id, row_diff.id)].diff
    assert by_pair[(pdf_diff.id, row_diff.id)].diff["total"]["delta"] == "100.00"

    assert unmatched_docs == [pdf_unmatched.id]
    assert unmatched_sheets == [row_unmatched.id]

    report = crosscheck_records([pdf_match, pdf_diff, pdf_unmatched, row_match, row_diff, row_unmatched])
    rec_map = {r.id: r for r in (pdf_match, pdf_diff, pdf_unmatched, row_match, row_diff, row_unmatched) if r.id}
    issues = crosscheck_findings_to_issues(report, rec_map)
    assert any(i.code == "CROSSCHECK_MISMATCH" and i.field == "total" for i in issues[pdf_diff.id])
    assert any(i.code == "CROSSCHECK_MISMATCH" and i.field == "total" for i in issues[row_diff.id])
    assert any(i.code == "UNMATCHED_RECORD" for i in issues[pdf_unmatched.id])
    assert any(i.code == "UNMATCHED_RECORD" for i in issues[row_unmatched.id])


def test_compare_records_ignores_missing_optional_subtotal_on_summary_ledger() -> None:
    pdf = _snap(subtotal=Decimal("3770.00"), tax=Decimal("565.50"), total=Decimal("4335.50"))
    summary_row = _snap(source_kind="spreadsheet", subtotal=None, tax=None, total=Decimal("4335.50"))
    assert compare_records(pdf, summary_row) == {}


# ---------------------------------------------------------------------------
# 4. Full offline integration: every planted issue in samples/expected.json + upload order
# ---------------------------------------------------------------------------


def _upload_process(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
    filename: str,
    *,
    genai_client: FakeGenAIClient,
    force: bool = False,
) -> tuple[dict, dict, dict]:
    path = SAMPLES_DIR / filename
    url = "/documents?force=true" if force else "/documents"
    with path.open("rb") as f:
        up = api_client.post(
            url,
            headers=HEADERS,
            files={"file": (path.name, f, "application/octet-stream")},
        )
    assert up.status_code == 202, f"{filename}: {up.text}"
    up_body = up.json()
    doc_id = uuid.UUID(up_body["id"])
    job_id = uuid.UUID(up_body["job_id"])
    if not up_body["deduplicated"]:
        process_document(
            doc_id,
            job_id,
            session=db_session,
            settings=test_settings,
            genai_client=genai_client,
            today=date(2026, 12, 28),
        )
    st = api_client.get(f"/documents/{doc_id}", headers=HEADERS).json()
    res = api_client.get(f"/documents/{doc_id}/result", headers=HEADERS).json()
    return up_body, st, res


def test_all_planted_issues_in_samples_are_flagged_offline(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
) -> None:
    """Verify every planted issue in samples/expected.json is detected & stored offline."""
    default_fake = FakeGenAIClient()

    def smart_fake(prompt: str, images=None) -> LLMExtractionResult:
        res = default_fake.extract_invoice(prompt, images=images)
        if images and res.currency is None:
            res.currency = "BDT"
        return res

    fake = FakeGenAIClient(response=smart_fake)

    # Upload spreadsheet FIRST to verify counterpart records update when PDFs arrive later
    up_10, _, _ = _upload_process(api_client, db_session, test_settings, "10_register.xlsx", genai_client=fake)
    up_01, _, res_01 = _upload_process(api_client, db_session, test_settings, "01_invoice_clean.pdf", genai_client=fake)
    _up_02, _, res_02 = _upload_process(api_client, db_session, test_settings, "02_invoice_wrong_total.pdf", genai_client=fake)
    _up_03, _, res_03 = _upload_process(api_client, db_session, test_settings, "03_invoice_missing_number.pdf", genai_client=fake)

    # 04_invoice_duplicate.pdf: default upload triggers SHA-256 duplicate_file_detected event
    up_04_dedup, _, _ = _upload_process(api_client, db_session, test_settings, "04_invoice_duplicate.pdf", genai_client=fake)
    assert up_04_dedup["deduplicated"] is True

    # Force-upload 04_invoice_duplicate.pdf: triggers DUPLICATE_INVOICE + pdf_to_pdf duplicate CrossCheck
    _up_04_force, _, res_04 = _upload_process(
        api_client, db_session, test_settings, "04_invoice_duplicate.pdf", genai_client=fake, force=True
    )

    _up_05, _, _ = _upload_process(api_client, db_session, test_settings, "05_three_invoices.pdf", genai_client=fake)
    _up_12, _, res_12 = _upload_process(api_client, db_session, test_settings, "12_register.csv", genai_client=fake)
    _up_13, st_13, _ = _upload_process(api_client, db_session, test_settings, "13_corrupted.pdf", genai_client=fake)

    # Rejected invalid files (14_renamed_program.pdf & 15_empty.csv)
    for bad_name, expected_code in (
        ("14_renamed_program.pdf", "UNSUPPORTED_FILE_TYPE"),
        ("15_empty.csv", "EMPTY_FILE"),
    ):
        with (SAMPLES_DIR / bad_name).open("rb") as f:
            resp = api_client.post(
                "/documents",
                headers=HEADERS,
                files={"file": (bad_name, f, "application/octet-stream")},
            )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == expected_code

    # Re-fetch 10_register.xlsx after 01 and 05 arrived to confirm counterpart sync!
    res_10 = api_client.get(f"/documents/{up_10['id']}/result", headers=HEADERS).json()
    by_inv_10 = {r["invoice_number"]: r for r in res_10["records"]}

    # 1. 02_invoice_wrong_total.pdf -> TOTAL_MATH_MISMATCH
    assert res_02["result"]["needs_review"] is True
    assert any(i["code"] == "TOTAL_MATH_MISMATCH" for i in res_02["result"]["validation_issues"])

    # 2. 03_invoice_missing_number.pdf -> MISSING_REQUIRED_FIELD (invoice_number)
    assert res_03["result"]["needs_review"] is True
    assert any(
        i["code"] == "MISSING_REQUIRED_FIELD" and i["field"] == "invoice_number"
        for i in res_03["result"]["validation_issues"]
    )

    # 3. 04_invoice_duplicate.pdf -> DUPLICATE_INVOICE + pdf_to_pdf duplicate
    assert res_04["result"]["needs_review"] is True
    assert any(i["code"] == "DUPLICATE_INVOICE" for i in res_04["result"]["validation_issues"])
    assert any(
        cc["check_kind"] == "pdf_to_pdf" and cc["outcome"] == "duplicate"
        for cc in res_04["result"]["cross_checks"]
    )

    # 4. 10_register.xlsx POS-1001 -> CROSSCHECK_MISMATCH vs 01_invoice_clean.pdf & TOTAL_MATH_MISMATCH
    assert by_inv_10["POS-1001"]["needs_review"] is True
    assert any(
        i["code"] == "CROSSCHECK_MISMATCH" and i["field"] == "total"
        for i in by_inv_10["POS-1001"]["validation_issues"]
    )
    assert any(
        cc["check_kind"] == "pdf_to_excel" and cc["outcome"] == "discrepancy"
        for cc in by_inv_10["POS-1001"]["cross_checks"]
    )
    # And STD-301 / STD-302 became matched (UNMATCHED_RECORD cleared!)
    assert not any(
        i["code"] == "UNMATCHED_RECORD" for i in by_inv_10["STD-301"]["validation_issues"]
    )
    assert any(
        cc["check_kind"] == "pdf_to_excel" and cc["outcome"] == "matched"
        for cc in by_inv_10["STD-301"]["cross_checks"]
    )
    # 5. 10_register.xlsx POS-1099 -> UNMATCHED_RECORD
    assert any(
        i["code"] == "UNMATCHED_RECORD" for i in by_inv_10["POS-1099"]["validation_issues"]
    )

    # 6. 12_register.csv MMT-2040 -> TOTAL_MATH_MISMATCH
    mmt_csv = next(r for r in res_12["records"] if r["invoice_number"] == "MMT-2040")
    assert mmt_csv["needs_review"] is True
    assert any(i["code"] == "TOTAL_MATH_MISMATCH" for i in mmt_csv["validation_issues"])

    # 7. 13_corrupted.pdf -> failed / CORRUPT_FILE
    assert st_13["status"] == "failed"
    assert st_13["error_code"] == "CORRUPT_FILE"

    # 8. Every error & processing event stored in DB
    all_issues = db_session.scalars(select(ValidationIssue)).all()
    all_ccs = db_session.scalars(select(CrossCheck)).all()
    all_events = db_session.scalars(select(ProcessingEvent)).all()
    assert len(all_issues) > 0
    assert len(all_ccs) > 0
    event_types = {ev.event_type for ev in all_events}
    assert {
        "upload_accepted",
        "upload_rejected",
        "duplicate_file_detected",
        "job_started",
        "parse_completed",
        "validation_completed",
        "crosscheck_completed",
        "job_completed",
        "job_failed",
    }.issubset(event_types)
