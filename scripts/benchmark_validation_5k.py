"""Benchmark targeted validation & cross-checking with 5,000 seeded records in a throwaway PostgreSQL DB.

Creates a separate throwaway database on the running PostgreSQL instance, runs Alembic migrations,
seeds 5,000 extracted records (with 10,000 line items, 1,200 cross-checks, and 800 validation issues),
verifies PostgreSQL index plans and correctness, times file validation and PATCH re-validation, and
drops the throwaway database in `finally`. Never prints .env or credentials.
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, func, insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings
from app.extraction.extractor import normalize_invoice_number, normalize_supplier_name
from app.models import CrossCheck, Record, RecordLineItem, SourceFile, ValidationIssue
from app.validation.service import (
    revalidate_and_crosscheck_record,
    validate_and_crosscheck_source_file,
)

REF_TODAY = date(2026, 12, 28)
SEED_RECORD_COUNT = 5000
SUPPLIER_COUNT = 50


@contextmanager
def _count_loaded_records(session: Session):
    loaded_ids: set[uuid.UUID] = set()

    def _on_load(target: Record, _ctx) -> None:
        loaded_ids.add(target.id)

    event.listen(Record, "load", _on_load)
    try:
        yield loaded_ids
    finally:
        event.remove(Record, "load", _on_load)


def _percentile(vals: list[float], pct: float) -> float:
    s = sorted(vals)
    if len(s) == 1:
        return round(s[0], 2)
    idx = (len(s) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(s) - 1)
    return round(s[lo] + (s[hi] - s[lo]) * (idx - lo), 2)


def _seed_5000_records(session: Session) -> dict[str, Any]:
    """Bulk-seed 5,000 records (3,500 PDFs + 1,500 spreadsheet rows), 10,000 line items, 1,200 cross-checks."""
    now = datetime.now(timezone.utc)
    suppliers = [
        (f"Bench Supplier {i:02d} Industrial Ltd", normalize_supplier_name(f"Bench Supplier {i:02d} Industrial Ltd"))
        for i in range(SUPPLIER_COUNT)
    ]

    source_files_rows: list[dict[str, Any]] = []
    records_rows: list[dict[str, Any]] = []
    line_items_rows: list[dict[str, Any]] = []
    issues_rows: list[dict[str, Any]] = []
    crosschecks_rows: list[dict[str, Any]] = []

    # 3,500 single-invoice PDFs
    pdf_ids_by_idx: dict[int, uuid.UUID] = {}
    base_date = date(2025, 12, 1)

    for i in range(3500):
        sf_id = uuid.uuid4()
        rec_id = uuid.uuid4()
        pdf_ids_by_idx[i] = rec_id
        sup_raw, sup_norm = suppliers[i % SUPPLIER_COUNT]
        inv_num = f"BCH-2026-{i:05d}"
        inv_date = base_date + timedelta(days=i % 365)
        sub = Decimal(str(200 + (i * 13) % 9500)).quantize(Decimal("0.01"))
        tax = (sub * Decimal("0.15")).quantize(Decimal("0.01"))
        tot = sub + tax
        amt1 = (sub * Decimal("0.60")).quantize(Decimal("0.01"))
        amt2 = sub - amt1

        source_files_rows.append(
            {
                "id": sf_id,
                "original_filename": f"bench_pdf_{i:05d}.pdf",
                "stored_path": f"/tmp/bench_pdf_{i:05d}.pdf",
                "mime_type": "application/pdf",
                "file_ext": "pdf",
                "source_kind": "pdf",
                "sha256": f"{i:064x}",
                "size_bytes": 4096,
                "status": "completed",
                "total_units": 1,
                "processed_units": 1,
                "created_at": now,
                "updated_at": now,
            }
        )
        records_rows.append(
            {
                "id": rec_id,
                "source_file_id": sf_id,
                "segment_index": 0,
                "source_kind": "pdf",
                "page_start": 1,
                "page_end": 1,
                "sheet_name": None,
                "row_number": None,
                "document_type": "invoice",
                "extraction_mode": "gemini_text",
                "extraction_status": "extracted",
                "validation_status": "valid",
                "needs_review": False,
                "invoice_number": inv_num,
                "norm_invoice_number": normalize_invoice_number(inv_num),
                "invoice_date": inv_date,
                "invoice_date_raw": inv_date.isoformat(),
                "supplier_name": sup_raw,
                "norm_supplier_name": sup_norm,
                "customer_name": "Demo Care Services Ltd",
                "currency": "BDT",
                "subtotal": sub,
                "tax": tax,
                "discount": None,
                "shipping": None,
                "total": tot,
                "uncertain_fields": [],
                "evidence_json": {},
                "raw_text": (
                    f"{sup_raw}\n{inv_num}\n{inv_date.isoformat()}\nDemo Care Services Ltd\n"
                    f"BDT\n{amt1:.2f}\n{amt2:.2f}\n{sub:.2f}\n{tax:.2f}\n{tot:.2f}"
                ),
                "is_manually_corrected": False,
                "created_at": now,
                "updated_at": now,
            }
        )
        line_items_rows.append(
            {
                "record_id": rec_id,
                "line_index": 0,
                "description": "Industrial Supply Part A",
                "quantity": Decimal("1"),
                "unit_price": amt1,
                "amount": amt1,
            }
        )
        line_items_rows.append(
            {
                "record_id": rec_id,
                "line_index": 1,
                "description": "Industrial Supply Part B",
                "quantity": Decimal("1"),
                "unit_price": amt2,
                "amount": amt2,
            }
        )

    # 1,500 spreadsheet rows across 15 workbooks (100 rows each):
    # - First 1,200 match PDFs 0..1199 (creating 1,200 existing CrossCheck rows)
    # - Remaining 300 are unmatched ledger rows (300 UNMATCHED_RECORD + 500 other seeded issues = 800 issues)
    unmatched_sheet_target: dict[str, Any] | None = None
    for s_idx in range(15):
        sf_id = uuid.uuid4()
        source_files_rows.append(
            {
                "id": sf_id,
                "original_filename": f"bench_register_{s_idx:02d}.xlsx",
                "stored_path": f"/tmp/bench_register_{s_idx:02d}.xlsx",
                "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "file_ext": "xlsx",
                "source_kind": "spreadsheet",
                "sha256": f"{(100000 + s_idx):064x}",
                "size_bytes": 32768,
                "status": "completed",
                "total_units": 1,
                "processed_units": 1,
                "created_at": now,
                "updated_at": now,
            }
        )
        for r_off in range(100):
            global_s = s_idx * 100 + r_off
            rec_id = uuid.uuid4()
            if global_s < 1200:
                # Matches PDF `global_s`
                pdf_row = records_rows[global_s]
                inv_num = pdf_row["invoice_number"]
                inv_date = pdf_row["invoice_date"]
                sup_raw = pdf_row["supplier_name"]
                sup_norm = pdf_row["norm_supplier_name"]
                sub = pdf_row["subtotal"]
                tax = pdf_row["tax"]
                tot = pdf_row["total"]
                crosschecks_rows.append(
                    {
                        "id": uuid.uuid4(),
                        "source_record_id": pdf_ids_by_idx[global_s],
                        "target_record_id": rec_id,
                        "check_kind": "pdf_to_excel",
                        "match_tier": "exact_inv_supplier",
                        "match_confidence": Decimal("1.000"),
                        "outcome": "matched",
                        "diff_json": {},
                        "created_at": now,
                    }
                )
            else:
                sup_raw, sup_norm = suppliers[global_s % SUPPLIER_COUNT]
                inv_num = f"LEDGER-ONLY-{global_s:05d}"
                inv_date = base_date + timedelta(days=global_s % 365)
                sub = Decimal("1000.00")
                tax = Decimal("150.00")
                tot = Decimal("1150.00")
                issues_rows.append(
                    {
                        "record_id": rec_id,
                        "code": "UNMATCHED_RECORD",
                        "severity": "warning",
                        "field_name": "invoice_number",
                        "message": f"No matching PDF or image invoice found for spreadsheet invoice '{inv_num}'.",
                        "expected_value": None,
                        "actual_value": inv_num,
                        "related_record_id": None,
                        "created_at": now,
                    }
                )
                if unmatched_sheet_target is None:
                    unmatched_sheet_target = {
                        "id": rec_id,
                        "invoice_number": inv_num,
                        "invoice_date": inv_date,
                        "supplier_name": sup_raw,
                        "subtotal": sub,
                        "tax": tax,
                        "total": tot,
                    }

            amt1 = (sub * Decimal("0.50")).quantize(Decimal("0.01"))
            amt2 = sub - amt1
            records_rows.append(
                {
                    "id": rec_id,
                    "source_file_id": sf_id,
                    "segment_index": r_off,
                    "source_kind": "spreadsheet",
                    "page_start": None,
                    "page_end": None,
                    "sheet_name": "Register",
                    "row_number": r_off + 2,
                    "document_type": "invoice",
                    "extraction_mode": "spreadsheet_map",
                    "extraction_status": "extracted",
                    "validation_status": "valid",
                    "needs_review": False,
                    "invoice_number": inv_num,
                    "norm_invoice_number": normalize_invoice_number(inv_num),
                    "invoice_date": inv_date,
                    "invoice_date_raw": inv_date.isoformat(),
                    "supplier_name": sup_raw,
                    "norm_supplier_name": sup_norm,
                    "customer_name": "Demo Care Services Ltd",
                    "currency": "BDT",
                    "subtotal": sub,
                    "tax": tax,
                    "discount": None,
                    "shipping": None,
                    "total": tot,
                    "uncertain_fields": [],
                    "evidence_json": {},
                    "raw_text": (
                        f"{sup_raw} {inv_num} {inv_date.isoformat()} Demo Care Services Ltd "
                        f"BDT {amt1:.2f} {amt2:.2f} {sub:.2f} {tax:.2f} {tot:.2f}"
                    ),
                    "is_manually_corrected": False,
                    "created_at": now,
                    "updated_at": now,
                }
            )
            line_items_rows.append(
                {
                    "record_id": rec_id,
                    "line_index": 0,
                    "description": "Ledger Line 1",
                    "quantity": Decimal("1"),
                    "unit_price": amt1,
                    "amount": amt1,
                }
            )
            line_items_rows.append(
                {
                    "record_id": rec_id,
                    "line_index": 1,
                    "description": "Ledger Line 2",
                    "quantity": Decimal("1"),
                    "unit_price": amt2,
                    "amount": amt2,
                }
            )

    for k in range(500):
        issues_rows.append(
            {
                "record_id": pdf_ids_by_idx[2000 + k],
                "code": "LOW_OCR_CONFIDENCE",
                "severity": "warning",
                "field_name": None,
                "message": "Seeded OCR warning.",
                "expected_value": None,
                "actual_value": None,
                "related_record_id": None,
                "created_at": now,
            }
        )

    for chunk_start in range(0, len(source_files_rows), 1000):
        session.execute(insert(SourceFile), source_files_rows[chunk_start : chunk_start + 1000])
    for chunk_start in range(0, len(records_rows), 1000):
        session.execute(insert(Record), records_rows[chunk_start : chunk_start + 1000])
    for chunk_start in range(0, len(line_items_rows), 2000):
        session.execute(insert(RecordLineItem), line_items_rows[chunk_start : chunk_start + 2000])
    session.execute(insert(CrossCheck), crosschecks_rows)
    session.execute(insert(ValidationIssue), issues_rows)
    session.commit()
    session.execute(text("ANALYZE;"))
    session.commit()

    assert unmatched_sheet_target is not None
    sample_pdf = records_rows[2500]
    return {
        "seeded_records": len(records_rows),
        "seeded_line_items": len(line_items_rows),
        "seeded_crosschecks": len(crosschecks_rows),
        "seeded_issues": len(issues_rows),
        "sample_crosscheck_id": crosschecks_rows[0]["id"],
        "unmatched_sheet_target": unmatched_sheet_target,
        "sample_pdf_target": {
            "id": sample_pdf["id"],
            "invoice_number": sample_pdf["invoice_number"],
            "invoice_date": sample_pdf["invoice_date"],
            "supplier_name": sample_pdf["supplier_name"],
            "subtotal": sample_pdf["subtotal"],
            "tax": sample_pdf["tax"],
            "total": sample_pdf["total"],
        },
    }


def _create_file_with_records(
    session: Session,
    *,
    filename: str,
    source_kind: str,
    rows: list[dict[str, Any]],
) -> tuple[SourceFile, list[Record]]:
    ext = "xlsx" if source_kind == "spreadsheet" else "pdf"
    sf = SourceFile(
        id=uuid.uuid4(),
        original_filename=filename,
        stored_path=f"/tmp/{uuid.uuid4()}.{ext}",
        mime_type="application/pdf" if ext == "pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        file_ext=ext,
        source_kind=source_kind,
        sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        size_bytes=2048,
        status="validating",
    )
    session.add(sf)
    session.flush()

    recs: list[Record] = []
    for idx, r in enumerate(rows):
        inv_num = r.get("invoice_number")
        inv_date: date | None = r.get("invoice_date")
        sup = r.get("supplier_name")
        sub: Decimal = r["subtotal"]
        tax: Decimal = r["tax"]
        tot: Decimal = r["total"]
        doc_type = r.get("document_type", "invoice")
        cust = r.get("customer_name", None if doc_type == "receipt" else "Demo Care Services Ltd")
        raw_parts = [
            p
            for p in (
                sup,
                inv_num,
                inv_date.isoformat() if inv_date else None,
                cust,
                "BDT",
                f"{sub:.2f}",
                f"{tax:.2f}",
                f"{tot:.2f}",
            )
            if p
        ]
        rec = Record(
            id=uuid.uuid4(),
            source_file_id=sf.id,
            segment_index=idx,
            source_kind=source_kind,
            page_start=idx + 1 if source_kind != "spreadsheet" else None,
            page_end=idx + 1 if source_kind != "spreadsheet" else None,
            sheet_name="Sheet1" if source_kind == "spreadsheet" else None,
            row_number=idx + 2 if source_kind == "spreadsheet" else None,
            document_type=doc_type,
            extraction_mode="spreadsheet_map" if source_kind == "spreadsheet" else "gemini_text",
            extraction_status="extracted",
            invoice_number=inv_num,
            norm_invoice_number=normalize_invoice_number(inv_num),
            invoice_date=inv_date,
            invoice_date_raw=inv_date.isoformat() if inv_date else None,
            supplier_name=sup,
            norm_supplier_name=normalize_supplier_name(sup),
            customer_name=cust,
            currency="BDT",
            subtotal=sub,
            tax=tax,
            total=tot,
            raw_text="\n".join(raw_parts),
        )
        session.add(rec)
        recs.append(rec)
    session.commit()
    return sf, recs


def run_benchmark() -> dict[str, Any]:
    settings = get_settings()
    base_url = make_url(settings.database_url)
    main_db_name = base_url.database
    throwaway_db = f"invoiceproof_bench5k_{uuid.uuid4().hex[:8]}"

    maint_url = base_url.set(database="postgres")
    throwaway_url = base_url.set(database=throwaway_db)

    maint_engine = create_engine(maint_url, isolation_level="AUTOCOMMIT", future=True)

    # Record main DB count before benchmark to verify main DB is untouched
    main_engine = create_engine(base_url, future=True)
    with main_engine.connect() as conn:
        main_records_before = int(conn.execute(text("SELECT count(*) FROM records")).scalar_one())
    main_engine.dispose()

    bench_engine = None
    try:
        with maint_engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{throwaway_db}"'))

        # Run Alembic migrations against the separate throwaway database
        env = dict(os.environ)
        env["DATABASE_URL"] = throwaway_url.render_as_string(hide_password=False)
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )

        bench_engine = create_engine(throwaway_url, future=True)
        SessionLocal = sessionmaker(
            bind=bench_engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )

        with SessionLocal() as session:
            t_seed_0 = time.perf_counter()
            seed_meta = _seed_5000_records(session)
            seed_seconds = round(time.perf_counter() - t_seed_0, 3)

            # Verify PostgreSQL 16 EXPLAIN ANALYZE uses index scans (never Seq Scan on records)
            plan_inv = "\n".join(
                session.scalars(
                    text(
                        "EXPLAIN (ANALYZE, COSTS OFF) "
                        "SELECT id FROM records "
                        "WHERE extraction_status = 'extracted' "
                        "AND norm_invoice_number IS NOT NULL "
                        "AND norm_invoice_number IN ('BCH202602500')"
                    )
                ).all()
            )
            plan_sup_dt_tot = "\n".join(
                session.scalars(
                    text(
                        "EXPLAIN (ANALYZE, COSTS OFF) "
                        "SELECT id FROM records "
                        "WHERE extraction_status = 'extracted' "
                        "AND norm_supplier_name = 'bench supplier 00 industrial' "
                        "AND invoice_date = DATE '2026-03-15' "
                        "AND total BETWEEN 500.00 AND 500.04"
                    )
                ).all()
            )
            plan_dt_tot = "\n".join(
                session.scalars(
                    text(
                        "EXPLAIN (ANALYZE, COSTS OFF) "
                        "SELECT id, norm_supplier_name FROM records "
                        "WHERE extraction_status = 'extracted' "
                        "AND norm_supplier_name IS NOT NULL "
                        "AND invoice_date = DATE '2026-03-15' "
                        "AND total BETWEEN 500.00 AND 500.04"
                    )
                ).all()
            )
            for label, plan_txt in (
                ("norm_invoice_number", plan_inv),
                ("supplier_date_total", plan_sup_dt_tot),
                ("date_total", plan_dt_tot),
            ):
                assert "Seq Scan on records" not in plan_txt, f"Seq Scan in {label}: {plan_txt}"

            scenarios: dict[str, Any] = {}
            sample_cc_id = seed_meta["sample_crosscheck_id"]

            # 1. Clean unique PDF validation
            sf_clean, _ = _create_file_with_records(
                session,
                filename="new_unique.pdf",
                source_kind="pdf",
                rows=[
                    {
                        "invoice_number": "NEW-UNIQUE-001",
                        "invoice_date": date(2026, 11, 22),
                        "supplier_name": "Bench Supplier 01 Industrial Ltd",
                        "subtotal": Decimal("750.00"),
                        "tax": Decimal("112.50"),
                        "total": Decimal("862.50"),
                    }
                ],
            )
            sf_clean_id = sf_clean.id
            session.expunge_all()
            sf_clean = session.get(SourceFile, sf_clean_id)
            assert sf_clean is not None
            with _count_loaded_records(session) as loaded_1:
                t0 = time.perf_counter()
                validate_and_crosscheck_source_file(session, sf_clean, today=REF_TODAY)
                session.commit()
                ms_1 = round((time.perf_counter() - t0) * 1000.0, 2)
            assert len(loaded_1) == 1
            scenarios["1_unique_pdf"] = {"ms": ms_1, "records_loaded": len(loaded_1)}

            # 2. PDF matching & conflicting with seeded spreadsheet row -> CROSSCHECK_MISMATCH
            sheet_t = seed_meta["unmatched_sheet_target"]
            sf_conflict, conflict_recs = _create_file_with_records(
                session,
                filename="conflict_match.pdf",
                source_kind="pdf",
                rows=[
                    {
                        "invoice_number": sheet_t["invoice_number"],
                        "invoice_date": sheet_t["invoice_date"],
                        "supplier_name": sheet_t["supplier_name"],
                        "subtotal": sheet_t["subtotal"],
                        "tax": sheet_t["tax"],
                        "total": sheet_t["total"] + Decimal("50.00"),  # intentional discrepancy
                    }
                ],
            )
            conflict_pdf_id = conflict_recs[0].id
            sf_conflict_id = sf_conflict.id
            session.expunge_all()
            sf_conflict = session.get(SourceFile, sf_conflict_id)
            assert sf_conflict is not None
            with _count_loaded_records(session) as loaded_2:
                t0 = time.perf_counter()
                m2 = validate_and_crosscheck_source_file(session, sf_conflict, today=REF_TODAY)
                session.commit()
                ms_2 = round((time.perf_counter() - t0) * 1000.0, 2)
            assert len(loaded_2) == 2
            assert m2["pdf_to_excel_discrepancies"] == 1
            scenarios["2_pdf_to_excel_discrepancy"] = {"ms": ms_2, "records_loaded": len(loaded_2)}

            # 3. Exact duplicate PDF -> DUPLICATE_INVOICE
            pdf_t = seed_meta["sample_pdf_target"]
            sf_dup, dup_recs = _create_file_with_records(
                session,
                filename="dup_check.pdf",
                source_kind="pdf",
                rows=[
                    {
                        "invoice_number": pdf_t["invoice_number"],
                        "invoice_date": pdf_t["invoice_date"],
                        "supplier_name": pdf_t["supplier_name"],
                        "subtotal": pdf_t["subtotal"],
                        "tax": pdf_t["tax"],
                        "total": pdf_t["total"],
                    }
                ],
            )
            dup_id = dup_recs[0].id
            sf_dup_id = sf_dup.id
            session.expunge_all()
            sf_dup = session.get(SourceFile, sf_dup_id)
            assert sf_dup is not None
            with _count_loaded_records(session) as loaded_3:
                t0 = time.perf_counter()
                validate_and_crosscheck_source_file(session, sf_dup, today=REF_TODAY)
                session.commit()
                ms_3 = round((time.perf_counter() - t0) * 1000.0, 2)
            assert len(loaded_3) == 2
            dup_codes = set(
                session.scalars(
                    select(ValidationIssue.code).where(ValidationIssue.record_id == dup_id)
                ).all()
            )
            assert "DUPLICATE_INVOICE" in dup_codes
            scenarios["3_exact_duplicate_pdf"] = {"ms": ms_3, "records_loaded": len(loaded_3)}

            # 4. Likely-duplicate receipt (no invoice_number, same supplier + date + total)
            sf_likely, likely_recs = _create_file_with_records(
                session,
                filename="likely_receipt.pdf",
                source_kind="pdf",
                rows=[
                    {
                        "document_type": "receipt",
                        "invoice_number": None,
                        "invoice_date": pdf_t["invoice_date"],
                        "supplier_name": pdf_t["supplier_name"],
                        "subtotal": pdf_t["subtotal"],
                        "tax": pdf_t["tax"],
                        "total": pdf_t["total"],
                    }
                ],
            )
            likely_id = likely_recs[0].id
            sf_likely_id = sf_likely.id
            session.expunge_all()
            sf_likely = session.get(SourceFile, sf_likely_id)
            assert sf_likely is not None
            with _count_loaded_records(session) as loaded_4:
                t0 = time.perf_counter()
                validate_and_crosscheck_source_file(session, sf_likely, today=REF_TODAY)
                session.commit()
                ms_4 = round((time.perf_counter() - t0) * 1000.0, 2)
            assert len(loaded_4) == 3  # target receipt + sample_pdf_target + dup_check.pdf
            likely_codes = set(
                session.scalars(
                    select(ValidationIssue.code).where(ValidationIssue.record_id == likely_id)
                ).all()
            )
            assert "LIKELY_DUPLICATE" in likely_codes
            scenarios["4_likely_duplicate_receipt"] = {"ms": ms_4, "records_loaded": len(loaded_4)}

            # 5. Unrelated 10-row spreadsheet -> 0 PDFs marked UNMATCHED_RECORD
            sf_unrel, _ = _create_file_with_records(
                session,
                filename="unrelated_10_rows.xlsx",
                source_kind="spreadsheet",
                rows=[
                    {
                        "invoice_number": f"UNREL-99-{j:02d}",
                        "invoice_date": date(2026, 10, 1) + timedelta(days=j),
                        "supplier_name": "Completely Unrelated Vendor Co",
                        "subtotal": Decimal("300.00"),
                        "tax": Decimal("45.00"),
                        "total": Decimal("345.00"),
                    }
                    for j in range(10)
                ],
            )
            sf_unrel_id = sf_unrel.id
            session.expunge_all()
            sf_unrel = session.get(SourceFile, sf_unrel_id)
            assert sf_unrel is not None
            with _count_loaded_records(session) as loaded_5:
                t0 = time.perf_counter()
                validate_and_crosscheck_source_file(session, sf_unrel, today=REF_TODAY)
                session.commit()
                ms_5 = round((time.perf_counter() - t0) * 1000.0, 2)
            assert len(loaded_5) == 10
            unmatched_pdf_count = int(
                session.scalar(
                    select(func.count())
                    .select_from(ValidationIssue)
                    .join(Record, Record.id == ValidationIssue.record_id)
                    .where(
                        ValidationIssue.code == "UNMATCHED_RECORD",
                        Record.source_kind.in_(["pdf", "image"]),
                    )
                )
                or 0
            )
            assert unmatched_pdf_count == 0
            scenarios["5_unrelated_10row_spreadsheet"] = {
                "ms": ms_5,
                "records_loaded": len(loaded_5),
                "unmatched_pdfs_in_db": unmatched_pdf_count,
            }

            # 6. PATCH revalidation on conflict_pdf fixing total discrepancy
            session.expunge_all()
            conflict_rec = session.get(Record, conflict_pdf_id)
            assert conflict_rec is not None
            conflict_rec.total = sheet_t["total"]
            conflict_rec.is_manually_corrected = True
            session.flush()
            with _count_loaded_records(session) as loaded_6:
                t0 = time.perf_counter()
                m6 = revalidate_and_crosscheck_record(session, conflict_rec, today=REF_TODAY)
                session.commit()
                ms_6 = round((time.perf_counter() - t0) * 1000.0, 2)
            # conflict_rec was already in session prior to revalidate, so only sheet counterpart needed loading
            assert len(loaded_6) <= 2
            assert m6["errors"] == 0
            assert session.get(CrossCheck, sample_cc_id) is not None
            scenarios["6_patch_revalidation"] = {"ms": ms_6, "records_loaded": len(loaded_6)}

            # 7. 20-iteration distribution for file validation and PATCH revalidation
            file_latencies_ms: list[float] = []
            patch_latencies_ms: list[float] = []
            for k in range(20):
                sf_k, recs_k = _create_file_with_records(
                    session,
                    filename=f"iter_{k:02d}.pdf",
                    source_kind="pdf",
                    rows=[
                        {
                            "invoice_number": f"ITER-2026-{k:04d}",
                            "invoice_date": date(2026, 8, 1) + timedelta(days=k),
                            "supplier_name": f"Bench Supplier {k % SUPPLIER_COUNT:02d} Industrial Ltd",
                            "subtotal": Decimal("600.00"),
                            "tax": Decimal("90.00"),
                            "total": Decimal("690.00"),
                        }
                    ],
                )
                rec_k_id = recs_k[0].id
                sf_k_id = sf_k.id
                session.expunge_all()
                sf_k = session.get(SourceFile, sf_k_id)
                assert sf_k is not None
                t0 = time.perf_counter()
                validate_and_crosscheck_source_file(session, sf_k, today=REF_TODAY)
                session.commit()
                file_latencies_ms.append((time.perf_counter() - t0) * 1000.0)

                session.expunge_all()
                rec_k = session.get(Record, rec_k_id)
                assert rec_k is not None
                rec_k.customer_name = f"Updated Buyer {k}"
                session.flush()
                t1 = time.perf_counter()
                revalidate_and_crosscheck_record(session, rec_k, today=REF_TODAY)
                session.commit()
                patch_latencies_ms.append((time.perf_counter() - t1) * 1000.0)

            total_records_at_end = int(
                session.scalar(select(func.count()).select_from(Record)) or 0
            )
            total_ccs_at_end = int(
                session.scalar(select(func.count()).select_from(CrossCheck)) or 0
            )

    finally:
        if bench_engine is not None:
            bench_engine.dispose()
        with maint_engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{throwaway_db}" WITH (FORCE)'))
            remaining = int(
                conn.execute(
                    text("SELECT count(*) FROM pg_database WHERE datname = :d"),
                    {"d": throwaway_db},
                ).scalar_one()
            )
            assert remaining == 0, f"Throwaway database {throwaway_db} was not dropped!"
        maint_engine.dispose()

    main_engine_after = create_engine(base_url, future=True)
    with main_engine_after.connect() as conn:
        main_records_after = int(conn.execute(text("SELECT count(*) FROM records")).scalar_one())
    main_engine_after.dispose()
    assert main_records_after == main_records_before

    report = {
        "throwaway_database": throwaway_db,
        "throwaway_database_dropped": True,
        "main_database": main_db_name,
        "main_database_records_unchanged": main_records_after,
        "seeded_records": seed_meta["seeded_records"],
        "seeded_line_items": seed_meta["seeded_line_items"],
        "seeded_crosschecks": seed_meta["seeded_crosschecks"],
        "seeded_issues": seed_meta["seeded_issues"],
        "seed_seconds": seed_seconds,
        "final_records_in_throwaway_before_drop": total_records_at_end,
        "final_crosschecks_in_throwaway_before_drop": total_ccs_at_end,
        "postgres_index_plans_verified_no_seq_scan": True,
        "explain_plans": {
            "norm_invoice_number": plan_inv.splitlines()[0],
            "supplier_date_total": plan_sup_dt_tot.splitlines()[0],
            "date_total": plan_dt_tot.splitlines()[0],
        },
        "scenarios": scenarios,
        "file_validation_20_runs_ms": {
            "median_ms": _percentile(file_latencies_ms, 50),
            "p95_ms": _percentile(file_latencies_ms, 95),
            "mean_ms": round(statistics.mean(file_latencies_ms), 2),
            "min_ms": round(min(file_latencies_ms), 2),
            "max_ms": round(max(file_latencies_ms), 2),
        },
        "patch_revalidation_20_runs_ms": {
            "median_ms": _percentile(patch_latencies_ms, 50),
            "p95_ms": _percentile(patch_latencies_ms, 95),
            "mean_ms": round(statistics.mean(patch_latencies_ms), 2),
            "min_ms": round(min(patch_latencies_ms), 2),
            "max_ms": round(max(patch_latencies_ms), 2),
        },
    }
    print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    run_benchmark()
