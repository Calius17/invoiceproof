"""Tests for candidate-only validation/cross-checking, scoped CrossCheck updates, and unmatched PDF isolation.

Written first (TDD). Never calls the real Gemini API.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.extraction.extractor import normalize_invoice_number, normalize_supplier_name
from app.models import CrossCheck, Record, SourceFile, ValidationIssue
from app.validation.service import (
    revalidate_and_crosscheck_record,
    validate_and_crosscheck_source_file,
)
from tests.conftest import TEST_API_KEY

HEADERS = {"X-API-Key": TEST_API_KEY}
REF_TODAY = date(2026, 12, 28)


def _make_source_file(
    session: Session,
    *,
    filename: str,
    source_kind: str = "pdf",
    file_ext: str | None = None,
) -> SourceFile:
    ext = file_ext or ("xlsx" if source_kind == "spreadsheet" else "pdf")
    mime = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if ext == "xlsx"
        else "application/pdf"
    )
    sf = SourceFile(
        id=uuid.uuid4(),
        original_filename=filename,
        stored_path=f"/tmp/{uuid.uuid4()}.{ext}",
        mime_type=mime,
        file_ext=ext,
        source_kind=source_kind,
        sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        size_bytes=256,
        status="validating",
    )
    session.add(sf)
    session.flush()
    return sf


def _make_record(
    session: Session,
    source_file: SourceFile,
    *,
    segment_index: int = 0,
    document_type: str = "invoice",
    invoice_number: str | None = "INV-1000",
    invoice_date: date | None = date(2026, 11, 3),
    supplier_name: str | None = "Padma Office Supplies Ltd",
    customer_name: str | None = "Demo Care Services Ltd",
    currency: str | None = "BDT",
    subtotal: Decimal | None = Decimal("100.00"),
    tax: Decimal | None = Decimal("15.00"),
    total: Decimal | None = Decimal("115.00"),
    sheet_name: str | None = None,
    row_number: int | None = None,
) -> Record:
    raw_parts = [
        p
        for p in (
            supplier_name,
            invoice_number,
            invoice_date.isoformat() if invoice_date else None,
            customer_name,
            currency,
            f"{subtotal:.2f}" if subtotal is not None else None,
            f"{tax:.2f}" if tax is not None else None,
            f"{total:.2f}" if total is not None else None,
        )
        if p
    ]
    rec = Record(
        id=uuid.uuid4(),
        source_file_id=source_file.id,
        segment_index=segment_index,
        source_kind=source_file.source_kind,
        sheet_name=sheet_name or ("Sheet1" if source_file.source_kind == "spreadsheet" else None),
        row_number=row_number if row_number is not None else (2 if source_file.source_kind == "spreadsheet" else None),
        page_start=1 if source_file.source_kind != "spreadsheet" else None,
        page_end=1 if source_file.source_kind != "spreadsheet" else None,
        document_type=document_type,
        extraction_mode="spreadsheet_map" if source_file.source_kind == "spreadsheet" else "gemini_text",
        extraction_status="extracted",
        invoice_number=invoice_number,
        norm_invoice_number=normalize_invoice_number(invoice_number),
        invoice_date=invoice_date,
        invoice_date_raw=invoice_date.isoformat() if invoice_date else None,
        supplier_name=supplier_name,
        norm_supplier_name=normalize_supplier_name(supplier_name),
        customer_name=customer_name,
        currency=currency,
        subtotal=subtotal,
        tax=tax,
        total=total,
        raw_text="\n".join(raw_parts),
    )
    session.add(rec)
    session.flush()
    return rec


def _seed_unrelated_records(session: Session, count: int = 60) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = []
    base_date = date(2026, 1, 1)
    for idx in range(count):
        kind = "spreadsheet" if idx % 3 == 0 else "pdf"
        sf = _make_source_file(session, filename=f"seed_{idx:03d}.{ 'xlsx' if kind == 'spreadsheet' else 'pdf' }", source_kind=kind)
        sub = Decimal(str(500 + idx * 17))
        tax = (sub * Decimal("0.10")).quantize(Decimal("0.01"))
        rec = _make_record(
            session,
            sf,
            invoice_number=f"SEED-{idx:05d}",
            invoice_date=base_date + timedelta(days=idx % 250),
            supplier_name=f"Seed Supplier {idx:03d} Corp",
            subtotal=sub,
            tax=tax,
            total=sub + tax,
        )
        ids.append(rec.id)
    session.commit()
    return ids


@contextmanager
def _capture_loaded_records_and_sql(session: Session):
    loaded_record_ids: set[uuid.UUID] = set()
    sql_statements: list[str] = []

    def _on_load(target: Record, _context) -> None:
        loaded_record_ids.add(target.id)

    engine = session.get_bind()

    def _before_cursor_execute(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        sql_statements.append(statement)

    event.listen(Record, "load", _on_load)
    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        yield loaded_record_ids, sql_statements
    finally:
        event.remove(Record, "load", _on_load)
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)


def test_file_validation_queries_only_candidates_not_all_records(db_session: Session) -> None:
    """validate_and_crosscheck_source_file must only load target + matching candidate records."""
    _seed_unrelated_records(db_session, count=60)

    sheet_sf = _make_source_file(db_session, filename="ap_ledger.xlsx", source_kind="spreadsheet")
    matching_sheet = _make_record(
        db_session,
        sheet_sf,
        invoice_number="TARGET-701",
        invoice_date=date(2026, 11, 18),
        supplier_name="Northwind Industrial Ltd",
        subtotal=Decimal("2000.00"),
        tax=Decimal("200.00"),
        total=Decimal("2250.00"),  # intentional discrepancy vs PDF 2200.00
    )
    validate_and_crosscheck_source_file(db_session, sheet_sf, today=REF_TODAY)
    db_session.commit()

    pdf_sf = _make_source_file(db_session, filename="target_701.pdf", source_kind="pdf")
    target_pdf = _make_record(
        db_session,
        pdf_sf,
        invoice_number="TARGET-701",
        invoice_date=date(2026, 11, 18),
        supplier_name="Northwind Industrial Ltd",
        subtotal=Decimal("2000.00"),
        tax=Decimal("200.00"),
        total=Decimal("2200.00"),
    )
    db_session.commit()

    target_pdf_id = target_pdf.id
    matching_sheet_id = matching_sheet.id
    pdf_sf_id = pdf_sf.id

    # Clear identity map so every Record ORM row loaded from DB triggers the 'load' event
    db_session.expunge_all()
    fresh_pdf_sf = db_session.get(SourceFile, pdf_sf_id)
    assert fresh_pdf_sf is not None

    with _capture_loaded_records_and_sql(db_session) as (loaded_ids, statements):
        metrics = validate_and_crosscheck_source_file(db_session, fresh_pdf_sf, today=REF_TODAY)
        db_session.commit()

    assert loaded_ids == {target_pdf_id, matching_sheet_id}
    assert metrics["validated_records"] == 1
    assert metrics["pdf_to_excel_pairs"] == 1
    assert metrics["pdf_to_excel_discrepancies"] == 1

    # No full-table Record scan without candidate/id/source_file filters
    record_selects = [
        s.lower()
        for s in statements
        if "from records" in s.lower() and s.lstrip().lower().startswith("select")
    ]
    assert len(record_selects) >= 2
    for stmt in record_selects:
        assert any(
            col in stmt
            for col in (
                "source_file_id",
                "records.id",
                "norm_invoice_number",
                "norm_supplier_name",
                "invoice_date",
                "total",
            )
        ), f"Unfiltered records query detected: {stmt}"


def test_patch_revalidation_queries_only_candidates_not_all_records(
    api_client: TestClient,
    db_session: Session,
) -> None:
    """PATCH /records/{id} must re-validate & cross-check using only candidate records."""
    _seed_unrelated_records(db_session, count=60)

    pdf_sf = _make_source_file(db_session, filename="inv_888.pdf", source_kind="pdf")
    pdf_rec = _make_record(
        db_session,
        pdf_sf,
        invoice_number="INV-888",
        invoice_date=date(2026, 11, 20),
        supplier_name="Apex Bearings Ltd",
        subtotal=Decimal("400.00"),
        tax=Decimal("40.00"),
        total=Decimal("440.00"),
    )
    validate_and_crosscheck_source_file(db_session, pdf_sf, today=REF_TODAY)

    sheet_sf = _make_source_file(db_session, filename="reg_888.xlsx", source_kind="spreadsheet")
    sheet_rec = _make_record(
        db_session,
        sheet_sf,
        invoice_number="INV-888",
        invoice_date=date(2026, 11, 20),
        supplier_name="Apex Bearings Ltd",
        subtotal=Decimal("400.00"),
        tax=Decimal("40.00"),
        total=Decimal("490.00"),
    )
    validate_and_crosscheck_source_file(db_session, sheet_sf, today=REF_TODAY)
    db_session.commit()

    pdf_id = pdf_rec.id
    sheet_id = sheet_rec.id
    db_session.expunge_all()

    with _capture_loaded_records_and_sql(db_session) as (loaded_ids, _statements):
        resp = api_client.patch(
            f"/records/{sheet_id}",
            headers=HEADERS,
            json={"total": "440.00", "note": "Corrected typo in ledger"},
        )

    assert resp.status_code == 200, resp.text
    assert loaded_ids == {sheet_id, pdf_id}

    body = resp.json()
    assert body["needs_review"] is False
    assert body["validation_issues"] == []
    assert len(body["cross_checks"]) == 1
    assert body["cross_checks"][0]["outcome"] == "matched"


def test_only_affected_crosschecks_are_replaced_on_file_and_patch(
    api_client: TestClient,
    db_session: Session,
) -> None:
    """Validating a new file or PATCHing a record must not delete unrelated CrossCheck rows."""
    # Pair A: already matched
    pdf_a_sf = _make_source_file(db_session, filename="pair_a.pdf", source_kind="pdf")
    pdf_a = _make_record(
        db_session,
        pdf_a_sf,
        invoice_number="PAIR-A1",
        supplier_name="Alpha Steel Ltd",
        invoice_date=date(2026, 10, 5),
        subtotal=Decimal("1000.00"),
        tax=Decimal("150.00"),
        total=Decimal("1150.00"),
    )
    validate_and_crosscheck_source_file(db_session, pdf_a_sf, today=REF_TODAY)

    sheet_a_sf = _make_source_file(db_session, filename="pair_a.xlsx", source_kind="spreadsheet")
    sheet_a = _make_record(
        db_session,
        sheet_a_sf,
        invoice_number="PAIR-A1",
        supplier_name="Alpha Steel Ltd",
        invoice_date=date(2026, 10, 5),
        subtotal=Decimal("1000.00"),
        tax=Decimal("150.00"),
        total=Decimal("1150.00"),
    )
    validate_and_crosscheck_source_file(db_session, sheet_a_sf, today=REF_TODAY)
    db_session.commit()

    cc_a = db_session.scalar(
        select(CrossCheck).where(
            CrossCheck.source_record_id == pdf_a.id,
            CrossCheck.target_record_id == sheet_a.id,
        )
    )
    assert cc_a is not None
    original_cc_a_id = cc_a.id

    # Pair B: separate supplier & invoice with discrepancy
    pdf_b_sf = _make_source_file(db_session, filename="pair_b.pdf", source_kind="pdf")
    pdf_b = _make_record(
        db_session,
        pdf_b_sf,
        invoice_number="PAIR-B1",
        supplier_name="Beta Chemicals Ltd",
        invoice_date=date(2026, 10, 12),
        subtotal=Decimal("500.00"),
        tax=Decimal("50.00"),
        total=Decimal("550.00"),
    )
    validate_and_crosscheck_source_file(db_session, pdf_b_sf, today=REF_TODAY)

    sheet_b_sf = _make_source_file(db_session, filename="pair_b.xlsx", source_kind="spreadsheet")
    sheet_b = _make_record(
        db_session,
        sheet_b_sf,
        invoice_number="PAIR-B1",
        supplier_name="Beta Chemicals Ltd",
        invoice_date=date(2026, 10, 12),
        subtotal=Decimal("500.00"),
        tax=Decimal("50.00"),
        total=Decimal("600.00"),
    )
    validate_and_crosscheck_source_file(db_session, sheet_b_sf, today=REF_TODAY)
    db_session.commit()

    # Pair A's exact CrossCheck primary key must survive untouched after two unrelated files
    cc_a_after_files = db_session.get(CrossCheck, original_cc_a_id)
    assert cc_a_after_files is not None
    assert cc_a_after_files.outcome == "matched"

    # PATCH Pair B's spreadsheet total -> resolves discrepancy without deleting Pair A's CrossCheck
    resp_fix = api_client.patch(
        f"/records/{sheet_b.id}",
        headers=HEADERS,
        json={"total": "550.00", "note": "Reconciled with PDF"},
    )
    assert resp_fix.status_code == 200
    assert resp_fix.json()["cross_checks"][0]["outcome"] == "matched"
    assert db_session.get(CrossCheck, original_cc_a_id) is not None

    # PATCH Pair B's spreadsheet invoice_number away -> unlinks Pair B while Pair A stays intact
    resp_unlink = api_client.patch(
        f"/records/{sheet_b.id}",
        headers=HEADERS,
        json={"invoice_number": "PAIR-B999", "note": "Belongs to different invoice"},
    )
    assert resp_unlink.status_code == 200
    unlinked_sheet = resp_unlink.json()
    assert unlinked_sheet["cross_checks"] == []
    assert any(i["code"] == "UNMATCHED_RECORD" for i in unlinked_sheet["validation_issues"])

    pdf_b_detail = api_client.get(f"/records/{pdf_b.id}", headers=HEADERS).json()
    assert pdf_b_detail["cross_checks"] == []
    assert pdf_b_detail["validation_issues"] == []
    assert db_session.get(CrossCheck, original_cc_a_id) is not None


def test_unrelated_spreadsheet_does_not_mark_pdfs_as_unmatched(db_session: Session) -> None:
    """An unrelated spreadsheet must never mark existing or subsequent PDFs as UNMATCHED_RECORD."""
    pdf1_sf = _make_source_file(db_session, filename="acme_101.pdf", source_kind="pdf")
    pdf1 = _make_record(
        db_session,
        pdf1_sf,
        invoice_number="ACM-101",
        supplier_name="Acme Turbines Ltd",
        invoice_date=date(2026, 9, 10),
        subtotal=Decimal("300.00"),
        tax=Decimal("30.00"),
        total=Decimal("330.00"),
    )
    validate_and_crosscheck_source_file(db_session, pdf1_sf, today=REF_TODAY)

    pdf2_sf = _make_source_file(db_session, filename="cafe_receipt.pdf", source_kind="pdf")
    pdf2 = _make_record(
        db_session,
        pdf2_sf,
        document_type="receipt",
        invoice_number=None,
        customer_name=None,
        supplier_name="Corner Roasters",
        invoice_date=date(2026, 9, 11),
        subtotal=Decimal("20.00"),
        tax=Decimal("2.00"),
        total=Decimal("22.00"),
    )
    validate_and_crosscheck_source_file(db_session, pdf2_sf, today=REF_TODAY)
    db_session.commit()

    # Upload an unrelated spreadsheet (including one row that collides ONLY on invoice number "ACM-101"
    # under a completely incompatible supplier "Zeta Logistics")
    unrelated_sheet_sf = _make_source_file(
        db_session, filename="zeta_register.xlsx", source_kind="spreadsheet"
    )
    sheet_row1 = _make_record(
        db_session,
        unrelated_sheet_sf,
        segment_index=0,
        row_number=2,
        invoice_number="ZET-500",
        supplier_name="Zeta Logistics Inc",
        invoice_date=date(2026, 10, 1),
        subtotal=Decimal("900.00"),
        tax=Decimal("90.00"),
        total=Decimal("990.00"),
    )
    sheet_row2 = _make_record(
        db_session,
        unrelated_sheet_sf,
        segment_index=1,
        row_number=3,
        invoice_number="ACM-101",
        supplier_name="Zeta Logistics Inc",
        invoice_date=date(2026, 10, 2),
        subtotal=Decimal("800.00"),
        tax=Decimal("80.00"),
        total=Decimal("880.00"),
    )
    validate_and_crosscheck_source_file(db_session, unrelated_sheet_sf, today=REF_TODAY)
    db_session.commit()

    # Neither existing PDF may be marked UNMATCHED_RECORD
    for pdf_rec in (pdf1, pdf2):
        issues = db_session.scalars(
            select(ValidationIssue).where(ValidationIssue.record_id == pdf_rec.id)
        ).all()
        assert not any(i.code == "UNMATCHED_RECORD" for i in issues), (
            f"PDF {pdf_rec.invoice_number} was wrongly marked UNMATCHED_RECORD: {issues}"
        )

    # Both spreadsheet rows lack matching PDFs and DO receive UNMATCHED_RECORD
    for s_rec in (sheet_row1, sheet_row2):
        s_issues = db_session.scalars(
            select(ValidationIssue).where(ValidationIssue.record_id == s_rec.id)
        ).all()
        assert any(i.code == "UNMATCHED_RECORD" for i in s_issues)

    # Upload another unrelated PDF AFTER the spreadsheet exists -> also must NOT be UNMATCHED_RECORD
    pdf3_sf = _make_source_file(db_session, filename="karnaphuli.pdf", source_kind="pdf")
    pdf3 = _make_record(
        db_session,
        pdf3_sf,
        invoice_number="KM-077",
        supplier_name="Karnaphuli Hardware",
        invoice_date=date(2026, 11, 2),
        subtotal=Decimal("150.00"),
        tax=Decimal("15.00"),
        total=Decimal("165.00"),
    )
    validate_and_crosscheck_source_file(db_session, pdf3_sf, today=REF_TODAY)
    db_session.commit()

    pdf3_issues = db_session.scalars(
        select(ValidationIssue).where(ValidationIssue.record_id == pdf3.id)
    ).all()
    assert pdf3_issues == []


def test_multihop_counterpart_issues_and_crosschecks_preserved_on_patch(
    db_session: Session,
) -> None:
    """Unlinking a spreadsheet on PATCH must preserve the counterpart PDF's other duplicates & cross-checks."""
    pdf1_sf = _make_source_file(db_session, filename="orig.pdf", source_kind="pdf")
    pdf1 = _make_record(
        db_session,
        pdf1_sf,
        invoice_number="POS-1001",
        supplier_name="Padma Office Supplies Ltd",
        invoice_date=date(2026, 11, 3),
        subtotal=Decimal("3770.00"),
        tax=Decimal("565.50"),
        total=Decimal("4335.50"),
    )
    validate_and_crosscheck_source_file(db_session, pdf1_sf, today=REF_TODAY)

    dup_sf = _make_source_file(db_session, filename="dup.pdf", source_kind="pdf")
    pdf1_dup = _make_record(
        db_session,
        dup_sf,
        invoice_number="POS-1001",
        supplier_name="Padma Office Supplies Ltd",
        invoice_date=date(2026, 11, 3),
        subtotal=Decimal("3770.00"),
        tax=Decimal("565.50"),
        total=Decimal("4335.50"),
    )
    validate_and_crosscheck_source_file(db_session, dup_sf, today=REF_TODAY)

    likely_sf = _make_source_file(db_session, filename="receipt_same_amount.pdf", source_kind="pdf")
    likely_rec = _make_record(
        db_session,
        likely_sf,
        document_type="receipt",
        invoice_number=None,
        customer_name=None,
        supplier_name="Padma Office Supplies Ltd",
        invoice_date=date(2026, 11, 3),
        subtotal=Decimal("3770.00"),
        tax=Decimal("565.50"),
        total=Decimal("4335.50"),
    )
    validate_and_crosscheck_source_file(db_session, likely_sf, today=REF_TODAY)

    sheet_sf = _make_source_file(db_session, filename="reg.xlsx", source_kind="spreadsheet")
    sheet_rec = _make_record(
        db_session,
        sheet_sf,
        invoice_number="POS-1001",
        supplier_name="Padma Office Supplies Ltd",
        invoice_date=date(2026, 11, 3),
        subtotal=Decimal("3770.00"),
        tax=Decimal("565.50"),
        total=Decimal("4235.50"),
    )
    validate_and_crosscheck_source_file(db_session, sheet_sf, today=REF_TODAY)
    db_session.commit()

    pdf_dup_cc = db_session.scalar(
        select(CrossCheck).where(CrossCheck.check_kind == "pdf_to_pdf")
    )
    assert pdf_dup_cc is not None
    pdf_dup_cc_id = pdf_dup_cc.id

    # Edit sheet_rec to an unrelated invoice number & total so it unlinks from pdf1 & pdf1_dup
    sheet_rec.invoice_number = "POS-9999"
    sheet_rec.norm_invoice_number = normalize_invoice_number("POS-9999")
    sheet_rec.total = Decimal("4335.50")
    db_session.flush()

    revalidate_and_crosscheck_record(db_session, sheet_rec, today=REF_TODAY)
    db_session.commit()

    # pdf_to_pdf CrossCheck UUID between pdf1 and pdf1_dup must be preserved
    assert db_session.get(CrossCheck, pdf_dup_cc_id) is not None

    pdf1_issues = db_session.scalars(
        select(ValidationIssue).where(ValidationIssue.record_id == pdf1.id)
    ).all()
    pdf1_codes_targets = {(i.code, i.related_record_id) for i in pdf1_issues}
    assert ("DUPLICATE_INVOICE", pdf1_dup.id) in pdf1_codes_targets
    assert ("LIKELY_DUPLICATE", likely_rec.id) in pdf1_codes_targets
    assert not any(i.code == "CROSSCHECK_MISMATCH" for i in pdf1_issues)


def test_leading_zero_invoice_number_and_fuzzy_supplier_likely_duplicate_candidates(
    db_session: Session,
) -> None:
    """Candidate lookup handles leading-zero numeric invoice numbers and fuzzy-supplier likely duplicates."""
    _seed_unrelated_records(db_session, count=30)

    # 1. Leading-zero numeric invoice number ("00042" vs "42")
    pdf_lz_sf = _make_source_file(db_session, filename="inv_00042.pdf", source_kind="pdf")
    pdf_lz = _make_record(
        db_session,
        pdf_lz_sf,
        invoice_number="00042",
        supplier_name="Meghna Medical Traders",
        invoice_date=date(2026, 11, 8),
        subtotal=Decimal("200.00"),
        tax=Decimal("20.00"),
        total=Decimal("220.00"),
    )
    validate_and_crosscheck_source_file(db_session, pdf_lz_sf, today=REF_TODAY)

    sheet_lz_sf = _make_source_file(db_session, filename="reg_42.xlsx", source_kind="spreadsheet")
    sheet_lz = _make_record(
        db_session,
        sheet_lz_sf,
        invoice_number="42",
        supplier_name="Meghna Medical Traders",
        invoice_date=date(2026, 11, 8),
        subtotal=Decimal("200.00"),
        tax=Decimal("20.00"),
        total=Decimal("220.00"),
    )
    validate_and_crosscheck_source_file(db_session, sheet_lz_sf, today=REF_TODAY)
    db_session.commit()

    lz_cc = db_session.scalar(
        select(CrossCheck).where(
            CrossCheck.source_record_id == pdf_lz.id,
            CrossCheck.target_record_id == sheet_lz.id,
        )
    )
    assert lz_cc is not None
    assert lz_cc.outcome == "matched"
    sheet_lz_issues = db_session.scalars(
        select(ValidationIssue).where(ValidationIssue.record_id == sheet_lz.id)
    ).all()
    assert sheet_lz_issues == []

    # 2. Fuzzy supplier likely duplicate ("Padma Office Supplies Ltd" vs "Padma Office Supplie" within 0.02)
    fuzzy_a_sf = _make_source_file(db_session, filename="fuzzy_a.pdf", source_kind="pdf")
    fuzzy_a = _make_record(
        db_session,
        fuzzy_a_sf,
        invoice_number="POS-3301",
        supplier_name="Padma Office Supplies Ltd",
        invoice_date=date(2026, 11, 25),
        subtotal=Decimal("1000.00"),
        tax=Decimal("150.00"),
        total=Decimal("1150.00"),
    )
    validate_and_crosscheck_source_file(db_session, fuzzy_a_sf, today=REF_TODAY)

    fuzzy_b_sf = _make_source_file(db_session, filename="fuzzy_b.pdf", source_kind="pdf")
    fuzzy_b = _make_record(
        db_session,
        fuzzy_b_sf,
        document_type="receipt",
        invoice_number=None,
        customer_name=None,
        supplier_name="Padma Office Supplie",
        invoice_date=date(2026, 11, 25),
        subtotal=Decimal("1000.00"),
        tax=Decimal("150.01"),
        total=Decimal("1150.01"),
    )
    fuzzy_b_id = fuzzy_b.id
    fuzzy_a_id = fuzzy_a.id
    fuzzy_b_sf_id = fuzzy_b_sf.id
    db_session.commit()
    db_session.expunge_all()
    fresh_fuzzy_b_sf = db_session.get(SourceFile, fuzzy_b_sf_id)
    assert fresh_fuzzy_b_sf is not None

    with _capture_loaded_records_and_sql(db_session) as (fuzzy_loaded_ids, _stmts):
        validate_and_crosscheck_source_file(db_session, fresh_fuzzy_b_sf, today=REF_TODAY)
        db_session.commit()

    assert fuzzy_loaded_ids == {fuzzy_a_id, fuzzy_b_id}

    for rec_id, other_id in ((fuzzy_a_id, fuzzy_b_id), (fuzzy_b_id, fuzzy_a_id)):
        issues = db_session.scalars(
            select(ValidationIssue).where(ValidationIssue.record_id == rec_id)
        ).all()
        assert any(
            i.code == "LIKELY_DUPLICATE" and i.related_record_id == other_id for i in issues
        )


def test_samples_planted_issues_pdfs_first_without_false_unmatched_pdfs(
    api_client: TestClient,
    db_session: Session,
    test_settings,
) -> None:
    """Uploading all PDFs/images in samples/ before spreadsheets flags every planted issue without marking PDFs unmatched."""
    from pathlib import Path

    from app.extraction.client import FakeGenAIClient
    from app.schemas import LLMExtractionResult
    from app.worker.tasks import process_document

    samples_dir = Path("samples")
    default_fake = FakeGenAIClient()

    def smart_fake(prompt: str, images=None) -> LLMExtractionResult:
        res = default_fake.extract_invoice(prompt, images=images)
        if images and res.currency is None:
            res.currency = "BDT"
        return res

    fake = FakeGenAIClient(response=smart_fake)

    def _run_sample(name: str, *, force: bool = False) -> dict:
        fpath = samples_dir / name
        url = "/documents?force=true" if force else "/documents"
        with fpath.open("rb") as f:
            up = api_client.post(
                url,
                headers=HEADERS,
                files={"file": (fpath.name, f, "application/octet-stream")},
            )
        assert up.status_code == 202, f"{name}: {up.text}"
        body = up.json()
        if not body["deduplicated"]:
            process_document(
                uuid.UUID(body["id"]),
                uuid.UUID(body["job_id"]),
                session=db_session,
                settings=test_settings,
                genai_client=fake,
                today=REF_TODAY,
            )
        return api_client.get(f"/documents/{body['id']}/result", headers=HEADERS).json()

    # Upload all valid PDFs & images FIRST
    for doc_name in (
        "01_invoice_clean.pdf",
        "02_invoice_wrong_total.pdf",
        "03_invoice_missing_number.pdf",
        "05_three_invoices.pdf",
        "06_receipt_photo.jpg",
        "07_invoice_scan.png",
        "08_scanned_only.pdf",
        "09_two_page.tiff",
    ):
        _run_sample(doc_name)
    res_04 = _run_sample("04_invoice_duplicate.pdf", force=True)

    # Now upload all 3 spreadsheets
    res_10 = _run_sample("10_register.xlsx")
    res_11 = _run_sample("11_legacy_register.xls")
    res_12 = _run_sample("12_register.csv")

    # Verify NO PDF or image record in the database was marked UNMATCHED_RECORD
    doc_records = db_session.scalars(
        select(Record).where(Record.source_kind.in_(["pdf", "image"]))
    ).all()
    assert len(doc_records) == 12
    for drec in doc_records:
        d_issues = db_session.scalars(
            select(ValidationIssue).where(ValidationIssue.record_id == drec.id)
        ).all()
        assert not any(i.code == "UNMATCHED_RECORD" for i in d_issues), (
            f"Document record {drec.invoice_number} wrongly received UNMATCHED_RECORD"
        )

    # Verify all planted issues across PDFs and spreadsheets remain flagged
    assert any(i["code"] == "DUPLICATE_INVOICE" for i in res_04["result"]["validation_issues"])

    by_inv_10 = {r["invoice_number"]: r for r in res_10["records"]}
    assert any(
        i["code"] == "CROSSCHECK_MISMATCH" and i["field"] == "total"
        for i in by_inv_10["POS-1001"]["validation_issues"]
    )
    assert not any(
        i["code"] == "UNMATCHED_RECORD" for i in by_inv_10["STD-301"]["validation_issues"]
    )
    assert not any(
        i["code"] == "UNMATCHED_RECORD" for i in by_inv_10["STD-302"]["validation_issues"]
    )
    assert any(
        i["code"] == "UNMATCHED_RECORD" for i in by_inv_10["POS-1099"]["validation_issues"]
    )

    for r11 in res_11["records"]:
        assert any(i["code"] == "UNMATCHED_RECORD" for i in r11["validation_issues"])

    by_inv_12 = {r["invoice_number"]: r for r in res_12["records"]}
    assert any(
        i["code"] == "TOTAL_MATH_MISMATCH" for i in by_inv_12["MMT-2040"]["validation_issues"]
    )
    assert not any(
        i["code"] == "UNMATCHED_RECORD" for i in by_inv_12["POS-1017"]["validation_issues"]
    )

