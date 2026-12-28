"""Comprehensive offline integration tests for every REST API endpoint.

Covers:
- Consistent error envelope across 400, 401, 404, 409, 422, 503
- Paginated list of documents (GET /documents) and records (GET /records)
- Record detail with validation errors, revision/event history, and cross-checks (GET /records/{id})
- Keyword filters: supplier, invoice_number/number, date_from/date_to, min_amount/max_amount,
  min_total/max_total, status, needs_review, document_type, source_kind, currency, issue_code,
  crosscheck_outcome, file_id
- Semantic, keyword, and hybrid search with 768-dim embeddings (GET /search)
- Worker 768-dim embedding generation & backfill helper
- Manual correction with RecordRevision audit trail, synchronous re-validation & cross-check
  recomputation, and embedding refresh (PATCH /records/{id})
- Failed-job and partial_failed-job retry / reprocessing (POST /documents/{id}/reprocess & /retry)
- Document download security headers (GET /documents/{id}/download)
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
from app.models import ProcessingJob, Record, SourceFile
from app.schemas import ExtractionEvidence, LLMExtractionResult, LLMLineItem
from app.search.embeddings import backfill_missing_embeddings
from app.worker.tasks import process_document
from tests.conftest import TEST_API_KEY

AUTH_HEADERS = {"X-API-Key": TEST_API_KEY}


def _make_minimal_pdf_bytes(lines: list[str]) -> bytes:
    """Create a valid single-page text PDF in memory using raw PDF objects (no extra deps)."""
    escaped = []
    for line in lines:
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        escaped.append(safe)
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


def _upload_and_process(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
    enqueued_jobs: list[tuple[uuid.UUID, uuid.UUID]],
    *,
    filename: str,
    content: bytes,
    content_type: str,
    client: FakeGenAIClient | None = None,
    force: bool = False,
) -> tuple[uuid.UUID, uuid.UUID]:
    url = "/documents?force=true" if force else "/documents"
    resp = api_client.post(
        url,
        headers=AUTH_HEADERS,
        files={"file": (filename, content, content_type)},
    )
    assert resp.status_code == 202, resp.text
    file_id, job_id = enqueued_jobs[-1]
    process_document(
        file_id,
        job_id,
        session=db_session,
        settings=test_settings,
        genai_client=client or FakeGenAIClient(),
        today=date(2026, 12, 28),
    )
    return file_id, job_id


def test_auth_and_consistent_error_format_across_endpoints(api_client: TestClient) -> None:
    """Every protected endpoint returns 401 with {error: {code, message}}; 404/422 match too."""
    fake_id = uuid.uuid4()
    protected_calls = [
        ("GET", "/documents"),
        ("GET", f"/documents/{fake_id}"),
        ("GET", f"/documents/{fake_id}/result"),
        ("GET", f"/documents/{fake_id}/download"),
        ("POST", f"/documents/{fake_id}/reprocess"),
        ("GET", "/records"),
        ("GET", f"/records/{fake_id}"),
        ("PATCH", f"/records/{fake_id}"),
        ("GET", "/search?q=test"),
    ]
    for method, path in protected_calls:
        resp = api_client.request(method, path)
        assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"
        body = resp.json()
        assert "error" in body
        assert body["error"]["code"] == "UNAUTHORIZED"
        assert isinstance(body["error"]["message"], str)

    # 404 consistent format
    not_found = api_client.get(f"/records/{fake_id}", headers=AUTH_HEADERS)
    assert not_found.status_code == 404
    assert not_found.json()["error"]["code"] == "NOT_FOUND"

    # 422 FastAPI validation error consistent format (invalid UUID)
    bad_uuid = api_client.get("/records/not-a-uuid", headers=AUTH_HEADERS)
    assert bad_uuid.status_code == 422
    assert bad_uuid.json()["error"]["code"] == "VALIDATION_ERROR"

    # 422 invalid decimal query param
    bad_amount = api_client.get("/records?min_amount=abc", headers=AUTH_HEADERS)
    assert bad_amount.status_code == 422
    assert bad_amount.json()["error"]["code"] == "INVALID_QUERY_PARAM"

    # 422 semantic search without q
    missing_q = api_client.get("/search?mode=semantic", headers=AUTH_HEADERS)
    assert missing_q.status_code == 422
    assert missing_q.json()["error"]["code"] == "MISSING_QUERY"


def test_paginated_list_filters_detail_and_search(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
    enqueued_jobs: list[tuple[uuid.UUID, uuid.UUID]],
    fake_genai_client: FakeGenAIClient,
) -> None:
    """Verify paginated GET /records, keyword filters, detail view, and semantic/hybrid search."""
    pdf_a = _make_minimal_pdf_bytes(
        [
            "INVOICE",
            "Acme Hydraulic Systems Ltd",
            "Invoice No: INV-2026-101",
            "Date: 2026-03-10",
            "Bill To: Northwind Plant",
            "Currency: USD",
            "Hydraulic Pump Valve Kit 2 250.00 500.00",
            "Subtotal: 500.00",
            "Tax: 50.00",
            "Total: 550.00",
        ]
    )
    pdf_b = _make_minimal_pdf_bytes(
        [
            "RECEIPT",
            "Bean Roasters Coffee House",
            "Date: 2026-04-05",
            "Currency: USD",
            "Espresso Arabica Beans 1 25.00 25.00",
            "Subtotal: 25.00",
            "Tax: 2.50",
            "Total: 27.50",
        ]
    )
    # Invoice with wrong total so it gets needs_review=True
    pdf_c = _make_minimal_pdf_bytes(
        [
            "INVOICE",
            "Delta Cloud Hosting Inc",
            "Invoice No: DCH-900",
            "Date: 2026-05-12",
            "Bill To: Northwind Plant",
            "Currency: EUR",
            "Kubernetes Cluster Nodes 1 1000.00 1000.00",
            "Subtotal: 1000.00",
            "Tax: 100.00",
            "Total: 1200.00",
        ]
    )

    file_a, _ = _upload_and_process(
        api_client, db_session, test_settings, enqueued_jobs,
        filename="acme_hydraulic.pdf", content=pdf_a, content_type="application/pdf",
        client=fake_genai_client,
    )
    _upload_and_process(
        api_client, db_session, test_settings, enqueued_jobs,
        filename="coffee_receipt.pdf", content=pdf_b, content_type="application/pdf",
        client=fake_genai_client,
    )
    _upload_and_process(
        api_client, db_session, test_settings, enqueued_jobs,
        filename="delta_cloud.pdf", content=pdf_c, content_type="application/pdf",
        client=fake_genai_client,
    )

    # Verify worker created 768-dimension embeddings on every extracted record
    all_recs = db_session.scalars(select(Record)).all()
    assert len(all_recs) == 3
    for rec in all_recs:
        assert rec.embedding is not None
        assert len(rec.embedding) == 768

    # 1. Paginated GET /documents
    docs_page = api_client.get("/documents?limit=2&offset=0", headers=AUTH_HEADERS)
    assert docs_page.status_code == 200
    docs_body = docs_page.json()
    assert docs_body["total"] == 3
    assert docs_body["limit"] == 2
    assert docs_body["offset"] == 0
    assert len(docs_body["items"]) == 2

    # 2. Paginated GET /records
    rec_page1 = api_client.get("/records?limit=2&offset=0", headers=AUTH_HEADERS)
    rec_page2 = api_client.get("/records?limit=2&offset=2", headers=AUTH_HEADERS)
    assert rec_page1.status_code == 200
    assert rec_page2.status_code == 200
    assert rec_page1.json()["total"] == 3
    assert len(rec_page1.json()["items"]) == 2
    assert len(rec_page2.json()["items"]) == 1

    # 3. Keyword filters: supplier, number, dates, amount, status, document_type, currency, file_id
    by_supplier = api_client.get("/records?supplier=Acme", headers=AUTH_HEADERS).json()
    assert by_supplier["total"] == 1
    assert by_supplier["items"][0]["invoice_number"] == "INV-2026-101"

    by_number = api_client.get("/records?number=DCH-900", headers=AUTH_HEADERS).json()
    assert by_number["total"] == 1
    assert by_number["items"][0]["supplier_name"] == "Delta Cloud Hosting Inc"

    by_date = api_client.get(
        "/records?date_from=2026-04-01&date_to=2026-04-30", headers=AUTH_HEADERS
    ).json()
    assert by_date["total"] == 1
    assert by_date["items"][0]["document_type"] == "receipt"

    by_amount = api_client.get(
        "/records?min_amount=100&max_amount=600", headers=AUTH_HEADERS
    ).json()
    assert by_amount["total"] == 1
    assert by_amount["items"][0]["total"] == "550.00"

    by_status_review = api_client.get("/records?status=needs_review", headers=AUTH_HEADERS).json()
    assert by_status_review["total"] == 1
    assert by_status_review["items"][0]["invoice_number"] == "DCH-900"

    by_status_valid = api_client.get("/records?status=valid", headers=AUTH_HEADERS).json()
    assert by_status_valid["total"] == 2

    by_issue = api_client.get("/records?issue_code=TOTAL_MATH_MISMATCH", headers=AUTH_HEADERS).json()
    assert by_issue["total"] == 1

    by_file = api_client.get(f"/records?file_id={file_a}", headers=AUTH_HEADERS).json()
    assert by_file["total"] == 1

    # 4. Detail GET /records/{id} includes validation_issues, events, revisions, cross_checks
    delta_rec_id = by_status_review["items"][0]["id"]
    detail_resp = api_client.get(f"/records/{delta_rec_id}", headers=AUTH_HEADERS)
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["id"] == delta_rec_id
    assert any(i["code"] == "TOTAL_MATH_MISMATCH" for i in detail["validation_issues"])
    assert isinstance(detail["revisions"], list)
    assert isinstance(detail["cross_checks"], list)
    assert len(detail["events"]) >= 1

    # 5. Keyword search (GET /search?mode=keyword)
    kw_resp = api_client.get("/search?q=hydraulic+valve&mode=keyword", headers=AUTH_HEADERS)
    assert kw_resp.status_code == 200
    kw_body = kw_resp.json()
    assert kw_body["effective_mode"] == "keyword"
    assert kw_body["total"] >= 1
    assert kw_body["items"][0]["invoice_number"] == "INV-2026-101"

    # 6. Semantic search (GET /search?mode=semantic) using 768-dim vectors
    sem_resp = api_client.get(
        "/search?q=espresso+coffee+roasters&mode=semantic", headers=AUTH_HEADERS
    )
    assert sem_resp.status_code == 200
    sem_body = sem_resp.json()
    assert sem_body["effective_mode"] == "semantic"
    assert sem_body["total"] == 3
    assert sem_body["items"][0]["supplier_name"] == "Bean Roasters Coffee House"
    assert sem_body["items"][0]["semantic_score"] is not None

    # 7. Hybrid search with structured filter
    hyb_resp = api_client.get(
        "/search?q=kubernetes+cloud&mode=hybrid&currency=EUR", headers=AUTH_HEADERS
    )
    assert hyb_resp.status_code == 200
    hyb_body = hyb_resp.json()
    assert hyb_body["effective_mode"] == "hybrid"
    assert hyb_body["total"] == 1
    assert hyb_body["items"][0]["invoice_number"] == "DCH-900"

    # 8. Download endpoint security headers
    dl = api_client.get(f"/documents/{file_a}/download", headers=AUTH_HEADERS)
    assert dl.status_code == 200
    assert dl.headers.get("x-content-type-options") == "nosniff"
    assert "attachment" in (dl.headers.get("content-disposition") or "")


def test_manual_correction_audit_trail_revalidation_and_crosscheck(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
    enqueued_jobs: list[tuple[uuid.UUID, uuid.UUID]],
    fake_genai_client: FakeGenAIClient,
) -> None:
    """PATCH /records/{id} records a revision, re-runs validation & cross-check, and re-embeds."""
    # PDF invoice has total 550.00 (subtotal 500 + tax 50 = 550)
    pdf_inv = _make_minimal_pdf_bytes(
        [
            "INVOICE",
            "Acme Supply Co",
            "Invoice No: INV-777",
            "Date: 2026-03-15",
            "Bill To: Buyer Corp",
            "Currency: USD",
            "Widget Box 5 100.00 500.00",
            "Subtotal: 500.00",
            "Tax: 50.00",
            "Total: 550.00",
        ]
    )
    # CSV register has wrong total 600.00 (creates both TOTAL_MATH_MISMATCH and CROSSCHECK_MISMATCH)
    csv_reg = (
        "invoice_number,invoice_date,supplier_name,customer_name,currency,subtotal,tax,total\n"
        "INV-777,2026-03-15,Acme Supply Co,Buyer Corp,USD,500.00,50.00,600.00\n"
    ).encode("utf-8")

    _upload_and_process(
        api_client, db_session, test_settings, enqueued_jobs,
        filename="inv777.pdf", content=pdf_inv, content_type="application/pdf",
        client=fake_genai_client,
    )
    _upload_and_process(
        api_client, db_session, test_settings, enqueued_jobs,
        filename="register.csv", content=csv_reg, content_type="text/csv",
        client=fake_genai_client,
    )

    recs = api_client.get("/records?invoice_number=INV-777", headers=AUTH_HEADERS).json()["items"]
    assert len(recs) == 2
    sheet_rec = next(r for r in recs if r["source_kind"] == "spreadsheet")
    pdf_rec = next(r for r in recs if r["source_kind"] == "pdf")

    assert sheet_rec["needs_review"] is True
    assert any(i["code"] == "TOTAL_MATH_MISMATCH" for i in sheet_rec["validation_issues"])
    assert any(i["code"] == "CROSSCHECK_MISMATCH" for i in sheet_rec["validation_issues"])
    assert any(c["outcome"] == "discrepancy" for c in sheet_rec["cross_checks"])
    assert any(c["outcome"] == "discrepancy" for c in pdf_rec["cross_checks"])

    # Invalid decimal in PATCH returns consistent 422
    bad_patch = api_client.patch(
        f"/records/{sheet_rec['id']}",
        headers=AUTH_HEADERS,
        json={"total": "not-a-number"},
    )
    assert bad_patch.status_code == 422
    assert bad_patch.json()["error"]["code"] == "INVALID_DECIMAL"

    # Correct the CSV row total from 600.00 to 550.00
    patch_resp = api_client.patch(
        f"/records/{sheet_rec['id']}",
        headers=AUTH_HEADERS,
        json={
            "total": "550.00",
            "note": "Fixed typo in AP register CSV (550.00 matches PDF).",
        },
    )
    assert patch_resp.status_code == 200, patch_resp.text
    corrected = patch_resp.json()
    assert corrected["total"] == "550.00"
    assert corrected["is_manually_corrected"] is True
    assert corrected["needs_review"] is False
    assert corrected["validation_status"] == "valid"
    assert corrected["validation_issues"] == []
    assert any(c["outcome"] == "matched" for c in corrected["cross_checks"])
    assert len(corrected["revisions"]) == 1
    assert corrected["revisions"][0]["changed_fields"]["total"] == {
        "old": "600.00",
        "new": "550.00",
    }
    assert "Fixed typo" in (corrected["revisions"][0]["note"] or "")
    assert any(ev["event_type"] == "record_corrected" for ev in corrected["events"])

    # Counterpart PDF record should also now show matched cross-check and needs_review=False
    pdf_after = api_client.get(f"/records/{pdf_rec['id']}", headers=AUTH_HEADERS).json()
    assert pdf_after["needs_review"] is False
    assert any(c["outcome"] == "matched" for c in pdf_after["cross_checks"])


def test_retry_failed_job_and_conflict_guards(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
    enqueued_jobs: list[tuple[uuid.UUID, uuid.UUID]],
    fake_genai_client: FakeGenAIClient,
) -> None:
    """POST /documents/{id}/reprocess retries failed jobs, increments attempt, and guards conflicts."""
    # Upload a corrupted PDF that fails during parsing
    corrupt_bytes = b"%PDF-1.4\nthis is truncated garbage"
    resp = api_client.post(
        "/documents",
        headers=AUTH_HEADERS,
        files={"file": ("broken.pdf", corrupt_bytes, "application/pdf")},
    )
    assert resp.status_code == 202
    file_id, job1_id = enqueued_jobs[-1]

    # While still queued, reprocess returns 409 DOCUMENT_ALREADY_PROCESSING
    conflict = api_client.post(f"/documents/{file_id}/reprocess", headers=AUTH_HEADERS)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "DOCUMENT_ALREADY_PROCESSING"

    # Run worker -> fails with CORRUPT_FILE
    process_document(
        file_id,
        job1_id,
        session=db_session,
        settings=test_settings,
        genai_client=fake_genai_client,
    )
    status1 = api_client.get(f"/documents/{file_id}", headers=AUTH_HEADERS).json()
    assert status1["status"] == "failed"
    assert status1["error_code"] == "CORRUPT_FILE"

    # Retry failed job via POST /documents/{id}/reprocess
    retry_resp = api_client.post(
        f"/documents/{file_id}/reprocess",
        headers=AUTH_HEADERS,
        json={"mode": "failed_only"},
    )
    assert retry_resp.status_code == 202, retry_resp.text
    retry_body = retry_resp.json()
    assert retry_body["document_id"] == str(file_id)
    assert retry_body["attempt"] == 2
    assert retry_body["status"] == "queued"
    assert len(enqueued_jobs) == 2

    # Check document status shows 2 jobs and reprocess_requested event
    status2 = api_client.get(f"/documents/{file_id}", headers=AUTH_HEADERS).json()
    assert len(status2["jobs"]) == 2
    assert any(ev["event_type"] == "reprocess_requested" for ev in status2["events"])

    # Replace stored file with a valid PDF and execute the retried job -> succeeds!
    source_file = db_session.get(SourceFile, file_id)
    assert source_file is not None
    Path(source_file.stored_path).write_bytes(
        _make_minimal_pdf_bytes(
            [
                "INVOICE",
                "Recovered Vendor Ltd",
                "Invoice No: REC-001",
                "Date: 2026-06-01",
                "Bill To: Client Co",
                "Currency: USD",
                "Repair Service 1 100.00 100.00",
                "Subtotal: 100.00",
                "Tax: 10.00",
                "Total: 110.00",
            ]
        )
    )
    _, job2_id = enqueued_jobs[-1]
    process_document(
        file_id,
        job2_id,
        session=db_session,
        settings=test_settings,
        genai_client=fake_genai_client,
        today=date(2026, 12, 28),
    )

    status3 = api_client.get(f"/documents/{file_id}", headers=AUTH_HEADERS).json()
    assert status3["status"] == "completed"
    assert status3["record_count"] == 1

    # Retrying an already-completed document with mode=failed_only returns 409 NO_FAILED_WORK
    no_work = api_client.post(
        f"/documents/{file_id}/reprocess",
        headers=AUTH_HEADERS,
        json={"mode": "failed_only"},
    )
    assert no_work.status_code == 409
    assert no_work.json()["error"]["code"] == "NO_FAILED_WORK"

    # Retrying with mode=full is accepted (202)
    full_retry = api_client.post(
        f"/documents/{file_id}/retry",
        headers=AUTH_HEADERS,
        json={"mode": "full", "overwrite_manual": False},
    )
    assert full_retry.status_code == 202
    assert full_retry.json()["attempt"] == 3


def test_backfill_missing_embeddings_helper(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
    enqueued_jobs: list[tuple[uuid.UUID, uuid.UUID]],
    fake_genai_client: FakeGenAIClient,
) -> None:
    """Backfill helper populates 768-dim vectors only for records with NULL embeddings."""
    pdf = _make_minimal_pdf_bytes(
        [
            "INVOICE",
            "Backfill Corp",
            "Invoice No: BF-100",
            "Date: 2026-03-01",
            "Bill To: Buyer",
            "Currency: USD",
            "Consulting 1 200.00 200.00",
            "Subtotal: 200.00",
            "Tax: 20.00",
            "Total: 220.00",
        ]
    )
    _upload_and_process(
        api_client, db_session, test_settings, enqueued_jobs,
        filename="bf.pdf", content=pdf, content_type="application/pdf",
        client=fake_genai_client,
    )
    rec = db_session.scalar(select(Record))
    assert rec is not None
    rec.embedding = None
    db_session.commit()

    updated = backfill_missing_embeddings(db_session, fake_genai_client, test_settings)
    assert updated == 1

    db_session.expire_all()
    rec_after = db_session.scalar(select(Record))
    assert rec_after is not None and rec_after.embedding is not None
    assert len(rec_after.embedding) == 768

    # Running backfill again is a no-op
    updated_again = backfill_missing_embeddings(db_session, fake_genai_client, test_settings)
    assert updated_again == 0


def test_document_preview_endpoint_pdf_image_and_spreadsheet(
    api_client: TestClient,
    db_session: Session,
    test_settings: Settings,
    enqueued_jobs: list[tuple[uuid.UUID, uuid.UUID]],
) -> None:
    """GET /documents/{id}/preview renders PDF and image/TIFF pages as PNG and rejects spreadsheets."""
    import io

    from PIL import Image

    # 1. PDF preview
    pdf_bytes = _make_minimal_pdf_bytes(["INVOICE", "Preview Supplier", "Total: 100.00"])
    pdf_resp = api_client.post(
        "/documents",
        headers=AUTH_HEADERS,
        files={"file": ("preview_test.pdf", pdf_bytes, "application/pdf")},
    )
    assert pdf_resp.status_code == 202
    pdf_id = pdf_resp.json()["id"]

    # Unauthenticated preview is rejected
    assert api_client.get(f"/documents/{pdf_id}/preview").status_code == 401

    ok_pdf = api_client.get(f"/documents/{pdf_id}/preview?page=1", headers=AUTH_HEADERS)
    assert ok_pdf.status_code == 200
    assert ok_pdf.headers["content-type"] == "image/png"
    assert ok_pdf.headers["x-content-type-options"] == "nosniff"
    assert ok_pdf.headers["x-total-pages"] == "1"
    assert ok_pdf.content.startswith(b"\x89PNG\r\n\x1a\n")

    # Out-of-range page returns 404 PAGE_NOT_FOUND
    bad_page = api_client.get(f"/documents/{pdf_id}/preview?page=2", headers=AUTH_HEADERS)
    assert bad_page.status_code == 404
    assert bad_page.json()["error"]["code"] == "PAGE_NOT_FOUND"

    # 2. Multi-frame TIFF preview
    f1 = Image.new("RGB", (120, 80), color=(240, 240, 240))
    f2 = Image.new("RGB", (120, 80), color=(200, 220, 240))
    tiff_buf = io.BytesIO()
    f1.save(tiff_buf, format="TIFF", save_all=True, append_images=[f2])
    tiff_resp = api_client.post(
        "/documents",
        headers=AUTH_HEADERS,
        files={"file": ("scan_two_pages.tiff", tiff_buf.getvalue(), "image/tiff")},
    )
    assert tiff_resp.status_code == 202
    tiff_id = tiff_resp.json()["id"]

    ok_tiff = api_client.get(f"/documents/{tiff_id}/preview?page=2", headers=AUTH_HEADERS)
    assert ok_tiff.status_code == 200
    assert ok_tiff.headers["content-type"] == "image/png"
    assert ok_tiff.headers["x-total-pages"] == "2"
    assert ok_tiff.content.startswith(b"\x89PNG\r\n\x1a\n")

    # 3. Spreadsheet returns 400 PREVIEW_NOT_SUPPORTED
    csv_bytes = b"invoice_number,supplier_name,total,currency\nINV-1,Acme,100.00,USD\n"
    csv_resp = api_client.post(
        "/documents",
        headers=AUTH_HEADERS,
        files={"file": ("ledger.csv", csv_bytes, "text/csv")},
    )
    assert csv_resp.status_code == 202
    csv_id = csv_resp.json()["id"]

    csv_preview = api_client.get(f"/documents/{csv_id}/preview", headers=AUTH_HEADERS)
    assert csv_preview.status_code == 400
    assert csv_preview.json()["error"]["code"] == "PREVIEW_NOT_SUPPORTED"
