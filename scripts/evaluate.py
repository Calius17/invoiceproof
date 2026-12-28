"""Run real evaluation on eval_data/ with response caching, rate limiting, and 1,000-page benchmark.

Never prints .env or API keys. Saves partial results if quota stops a run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import resource
import statistics
import sys
import tempfile
import time
import uuid
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Ensure repo root is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings, get_settings
from app.db import Base
from app.extraction.client import (
    ExtractionClientError,
    GenAIClient,
    GoogleGenAIClient,
    TransientExtractionError,
)
from app.extraction.extractor import normalize_invoice_number, normalize_supplier_name
from app.models import CrossCheck, ProcessingJob, Record, SourceFile, ValidationIssue
from app.parsing.pdf import extract_pdf_pages
from app.parsing.sniff import (
    EXT_MAP,
    SNIFF_HEADER_BYTES,
    UploadValidationError,
    validate_file_signature,
)
from app.parsing.splitter import PageInput, split_pages_into_segments
from app.schemas import LLMExtractionResult
from app.worker.tasks import process_document

EVAL_DIR = Path("eval_data")
EXPECTED_PATH = EVAL_DIR / "expected.json"
CACHE_PATH = EVAL_DIR / "eval_cache.json"
RESULTS_PATH = EVAL_DIR / "eval_results.json"
BENCH_PATH = EVAL_DIR / "bench_1000_pages.pdf"
BENCH_RESULTS_PATH = EVAL_DIR / "bench_1000_results.json"

HEADER_FIELDS = [
    "document_type",
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "currency",
    "subtotal",
    "tax",
    "discount",
    "shipping",
    "total",
]
MONEY_FIELDS = {"subtotal", "tax", "discount", "shipping", "total"}


class CachingGenAIClient:
    """Wraps GoogleGenAIClient with a persistent JSON cache keyed by model+prompt+image hashes."""

    def __init__(self, inner: GoogleGenAIClient, cache_path: Path, model_tag: str) -> None:
        self._inner = inner
        self._cache_path = cache_path
        self._model_tag = model_tag
        self.api_calls = 0
        self.cache_hits = 0
        self.quota_stopped = False
        self.quota_error: str | None = None
        if cache_path.exists():
            try:
                self._cache: dict[str, dict[str, Any]] = json.loads(
                    cache_path.read_text(encoding="utf-8")
                )
            except Exception:
                self._cache = {}
        else:
            self._cache = {}

    def _save_cache(self) -> None:
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._cache_path.write_text(
            json.dumps(self._cache, indent=2, sort_keys=True),
            encoding="utf-8",
        )

    def _key(
        self,
        prompt: str,
        system_instruction: str | None,
        images: list[tuple[bytes, str]] | None,
    ) -> str:
        h = hashlib.sha256()
        h.update(self._model_tag.encode("utf-8"))
        h.update(b"\x00")
        if system_instruction:
            h.update(system_instruction.encode("utf-8"))
            h.update(b"\x02")
        h.update(prompt.encode("utf-8"))
        if images:
            for data, mime in images:
                h.update(b"\x01")
                h.update(mime.encode("utf-8"))
                h.update(hashlib.sha256(data).digest())
        return h.hexdigest()

    def extract_invoice(
        self,
        prompt: str,
        *,
        system_instruction: str | None = None,
        images: list[tuple[bytes, str]] | None = None,
    ) -> LLMExtractionResult:
        key = self._key(prompt, system_instruction, images)
        if key in self._cache:
            self.cache_hits += 1
            return LLMExtractionResult.model_validate(self._cache[key])

        try:
            res = self._inner.extract_invoice(
                prompt,
                system_instruction=system_instruction,
                images=images,
            )
        except Exception as exc:
            msg = str(exc)
            if isinstance(exc, TransientExtractionError) or "429" in msg or "RESOURCE_EXHAUSTED" in msg or "quota" in msg.lower():
                self.quota_stopped = True
                self.quota_error = msg[:300]
            raise

        self.api_calls += 1
        self._cache[key] = res.model_dump(mode="json")
        self._save_cache()
        return res

    def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: str = "RETRIEVAL_DOCUMENT",
        output_dimensionality: int = 768,
    ) -> list[list[float]]:
        # Evaluation focuses on extraction, validation, latency, and error detection.
        # Return zero vectors here to avoid burning embedding quota during eval runs.
        return [[0.0] * output_dimensionality for _ in texts]


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    k = (len(ordered) - 1) * (p / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return round(ordered[lo], 2)
    val = ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)
    return round(val, 2)


def _norm_str(val: str | None) -> str | None:
    if val is None:
        return None
    s = " ".join(val.strip().lower().split())
    return s or None


def _to_dec(val: Any) -> Decimal | None:
    if val is None:
        return None
    try:
        d = Decimal(str(val).strip())
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _field_matches(field: str, expected: Any, actual: Any) -> bool:
    if expected is None and actual is None:
        return True
    if expected is None or actual is None:
        return False
    if field in MONEY_FIELDS:
        d_exp = _to_dec(expected)
        d_act = _to_dec(actual)
        if d_exp is None or d_act is None:
            return False
        return abs(d_exp - d_act) <= Decimal("0.01")
    if field == "invoice_number":
        return normalize_invoice_number(str(expected)) == normalize_invoice_number(str(actual))
    if field == "supplier_name":
        return normalize_supplier_name(str(expected)) == normalize_supplier_name(str(actual))
    if field == "invoice_date":
        return str(expected).strip() == str(actual).strip()
    return _norm_str(str(expected)) == _norm_str(str(actual))


def _line_item_key(item: dict[str, Any]) -> tuple[str | None, Decimal | None, Decimal | None, Decimal | None]:
    return (
        _norm_str(item.get("description")),
        _to_dec(item.get("quantity")),
        _to_dec(item.get("unit_price")),
        _to_dec(item.get("amount")),
    )


def _score_line_items(exp_items: list[dict[str, Any]], act_items: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Return (tp, fp, fn) matching full line-item tuple (desc + qty + unit_price + amount)."""
    exp_keys = Counter(_line_item_key(i) for i in exp_items)
    act_keys = Counter(_line_item_key(i) for i in act_items)
    tp = sum((exp_keys & act_keys).values())
    fp = max(0, len(act_items) - tp)
    fn = max(0, len(exp_items) - tp)
    return tp, fp, fn


def _record_to_dict(session, rec: Record) -> dict[str, Any]:
    issues = session.scalars(
        select(ValidationIssue).where(ValidationIssue.record_id == rec.id)
    ).all()
    ccs = session.scalars(
        select(CrossCheck).where(
            (CrossCheck.source_record_id == rec.id) | (CrossCheck.target_record_id == rec.id)
        )
    ).all()
    return {
        "document_type": rec.document_type,
        "invoice_number": rec.invoice_number,
        "invoice_date": rec.invoice_date.isoformat() if rec.invoice_date else None,
        "invoice_date_raw": rec.invoice_date_raw,
        "supplier_name": rec.supplier_name,
        "customer_name": rec.customer_name,
        "currency": rec.currency,
        "subtotal": str(rec.subtotal.quantize(Decimal("0.01"))) if rec.subtotal is not None else None,
        "tax": str(rec.tax.quantize(Decimal("0.01"))) if rec.tax is not None else None,
        "discount": str(rec.discount.quantize(Decimal("0.01"))) if rec.discount is not None else None,
        "shipping": str(rec.shipping.quantize(Decimal("0.01"))) if rec.shipping is not None else None,
        "total": str(rec.total.quantize(Decimal("0.01"))) if rec.total is not None else None,
        "extraction_mode": rec.extraction_mode,
        "extraction_status": rec.extraction_status,
        "needs_review": rec.needs_review,
        "line_items": [
            {
                "description": li.description,
                "quantity": str(li.quantity.normalize()) if li.quantity is not None else None,
                "unit_price": str(li.unit_price.quantize(Decimal("0.01"))) if li.unit_price is not None else None,
                "amount": str(li.amount.quantize(Decimal("0.01"))) if li.amount is not None else None,
            }
            for li in rec.line_items
        ],
        "issue_codes": sorted({i.code for i in issues}),
        "crosscheck_outcomes": sorted({c.outcome for c in ccs}),
    }


def _make_memory_session():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _fk(dbapi_conn, _rec) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)()


def run_benchmark_1000(pdf_path: Path) -> dict[str, Any]:
    """Time windowed parsing + deterministic splitting on the 1,000-page PDF and measure peak RSS."""
    print(f"Benchmarking {pdf_path} ...")
    t0 = time.monotonic()
    parsed = extract_pdf_pages(
        pdf_path,
        window_pages=25,
        max_pages=1200,
        enable_ocr_fallback=True,
    )
    parse_s = time.monotonic() - t0

    t1 = time.monotonic()
    page_inputs = [
        PageInput(
            page_number=p.page_number,
            text=p.text,
            extraction_method=p.extraction_method,
            ocr_confidence=p.ocr_confidence,
            needs_vision=p.needs_vision,
            error=p.error,
        )
        for p in parsed.pages
    ]
    segments = split_pages_into_segments(page_inputs, max_pages_per_invoice=15)
    split_s = time.monotonic() - t1

    total_s = parse_s + split_s
    # On Linux, ru_maxrss is in kilobytes
    peak_rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    result = {
        "filename": pdf_path.name,
        "size_bytes": pdf_path.stat().st_size,
        "total_pages": parsed.total_pages,
        "digital_pages": sum(1 for p in parsed.pages if p.extraction_method == "pdfplumber"),
        "ocr_pages": sum(1 for p in parsed.pages if p.extraction_method == "ocr_tesseract"),
        "segments_found": len(segments),
        "expected_segments": 500,
        "parse_seconds": round(parse_s, 3),
        "split_seconds": round(split_s, 3),
        "total_seconds": round(total_s, 3),
        "pages_per_second": round(parsed.total_pages / total_s, 2) if total_s > 0 else None,
        "peak_rss_mb": round(peak_rss_mb, 2),
        "note": "Measures local pdfplumber windowed parsing + deterministic splitting (no LLM calls).",
    }
    BENCH_RESULTS_PATH.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    return result


def run_evaluation(
    *,
    delay_override: float | None = None,
    max_files: int | None = None,
) -> dict[str, Any]:
    manifest = json.loads(EXPECTED_PATH.read_text(encoding="utf-8"))
    ref_date = date.fromisoformat(manifest["reference_date"])
    files_map: dict[str, dict[str, Any]] = manifest["files"]

    base_settings = get_settings()
    if not base_settings.gemini_api_key.strip():
        raise RuntimeError("GEMINI_API_KEY is not configured in environment/.env.")

    settings = base_settings.model_copy(
        update={
            "gemini_request_delay_seconds": (
                delay_override
                if delay_override is not None
                else base_settings.gemini_request_delay_seconds
            ),
            "gemini_max_retries": 2,
            "gemini_backoff_max_seconds": 25.0,
        }
    )

    inner_client = GoogleGenAIClient(settings)
    model_tag = f"{settings.gemini_model}|{settings.effective_vision_model}"
    cached_client = CachingGenAIClient(inner_client, CACHE_PATH, model_tag)

    session = _make_memory_session()
    tmp_upload_dir = Path(tempfile.mkdtemp(prefix="invoiceproof_eval_"))
    settings = settings.model_copy(update={"upload_dir": str(tmp_upload_dir)})

    file_results: list[dict[str, Any]] = []
    field_correct: dict[str, int] = {f: 0 for f in HEADER_FIELDS}
    field_total: dict[str, int] = {f: 0 for f in HEADER_FIELDS}
    li_tp = 0
    li_fp = 0
    li_fn = 0
    issue_tp: Counter[str] = Counter()
    issue_fp: Counter[str] = Counter()
    issue_fn: Counter[str] = Counter()
    latencies_ms: list[float] = []
    latencies_live_llm_ms: list[float] = []
    latencies_cached_llm_ms: list[float] = []
    latencies_no_llm_ms: list[float] = []
    latencies_by_cat: dict[str, list[float]] = {}
    records_by_file: dict[str, list[tuple[SourceFile, list[Record]]]] = {}
    processed_count = 0
    quota_stopped = False

    ordered_files = sorted(files_map.items())
    if max_files is not None:
        ordered_files = ordered_files[:max_files]

    for fname, meta in ordered_files:
        fpath = EVAL_DIR / fname
        if not fpath.exists():
            continue
        category = meta.get("category", "other")
        expected_docs = meta.get("documents", [])
        expected_status = meta.get("expected_status", "completed")
        expected_error_code = meta.get("expected_error_code")

        t0 = time.monotonic()
        entry: dict[str, Any] = {
            "filename": fname,
            "category": category,
            "expected_status": expected_status,
            "expected_error_code": expected_error_code,
            "expected_record_count": len(expected_docs),
            "expected_issues": meta.get("expected_issues", []),
        }

        # Step 1: Validate upload signature/empty just like POST /documents
        try:
            raw_ext = fpath.suffix.lower().lstrip(".")
            if raw_ext not in EXT_MAP:
                raise UploadValidationError("UNSUPPORTED_FILE_TYPE", f"Unsupported extension: .{raw_ext}")
            file_ext, mime_type, source_kind = EXT_MAP[raw_ext]
            data = fpath.read_bytes()
            if len(data) == 0:
                raise UploadValidationError("EMPTY_FILE", f"File '{fname}' is empty (0 bytes).")
            dest = tmp_upload_dir / f"{uuid.uuid4()}.{file_ext}"
            dest.write_bytes(data)
            validate_file_signature(
                file_ext,
                data[:SNIFF_HEADER_BYTES],
                dest,
                original_filename=fname,
                max_archive_uncompressed_bytes=settings.max_archive_uncompressed_bytes,
                max_archive_expansion_ratio=settings.max_archive_expansion_ratio,
                max_archive_entries=settings.max_archive_entries,
            )
            sha256_hex = hashlib.sha256(data).hexdigest()
            size_bytes = len(data)
        except UploadValidationError as exc:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            entry.update(
                {
                    "actual_status": "rejected",
                    "actual_error_code": exc.code,
                    "actual_record_count": 0,
                    "elapsed_ms": round(elapsed_ms, 2),
                    "records": [],
                }
            )
            file_results.append(entry)
            print(f"[REJECT] {fname} -> {exc.code} ({elapsed_ms:.0f}ms)")
            continue
        except Exception as exc:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            entry.update(
                {
                    "actual_status": "failed",
                    "actual_error_code": type(exc).__name__,
                    "actual_record_count": 0,
                    "elapsed_ms": round(elapsed_ms, 2),
                    "records": [],
                }
            )
            file_results.append(entry)
            continue

        # Step 2: Persist SourceFile & ProcessingJob and execute worker
        sf = SourceFile(
            id=uuid.uuid4(),
            original_filename=fname,
            stored_path=str(dest),
            mime_type=mime_type,
            file_ext=file_ext,
            source_kind=source_kind,
            sha256=sha256_hex,
            size_bytes=size_bytes,
            status="queued",
        )
        job = ProcessingJob(
            id=uuid.uuid4(),
            source_file_id=sf.id,
            attempt=1,
            trigger="eval",
            state="queued",
        )
        session.add_all([sf, job])
        session.commit()

        calls_before = cached_client.api_calls
        hits_before = cached_client.cache_hits
        try:
            updated_sf = process_document(
                sf.id,
                job.id,
                session=session,
                settings=settings,
                genai_client=cached_client,
                today=ref_date,
            )
        except Exception as exc:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            session.rollback()
            sf_ref = session.get(SourceFile, sf.id)
            err_code = sf_ref.error_code if sf_ref else "EXCEPTION"
            entry.update(
                {
                    "actual_status": sf_ref.status if sf_ref else "failed",
                    "actual_error_code": err_code,
                    "actual_record_count": 0,
                    "elapsed_ms": round(elapsed_ms, 2),
                    "file_api_calls": cached_client.api_calls - calls_before,
                    "file_cache_hits": cached_client.cache_hits - hits_before,
                    "error": str(exc)[:300],
                    "records": [],
                }
            )
            file_results.append(entry)
            print(f"[ERROR]  {fname} -> {err_code}: {str(exc)[:120]}")
            if cached_client.quota_stopped or "429" in str(exc) or "quota" in str(exc).lower():
                quota_stopped = True
                print("Quota/rate-limit stop detected; saving partial results.")
                break
            continue

        elapsed_ms = (time.monotonic() - t0) * 1000.0
        file_api_calls = cached_client.api_calls - calls_before
        file_cache_hits = cached_client.cache_hits - hits_before
        if file_api_calls > 0:
            llm_bucket = "live_llm"
        elif file_cache_hits > 0:
            llm_bucket = "cached_llm"
        else:
            llm_bucket = "no_llm"
        recs = list(
            session.scalars(
                select(Record)
                .where(Record.source_file_id == sf.id)
                .order_by(Record.segment_index.asc())
            ).all()
        )
        records_by_file[fname] = (updated_sf, recs)
        entry.update(
            {
                "actual_status": updated_sf.status,
                "actual_error_code": updated_sf.error_code,
                "actual_record_count": len(recs),
                "elapsed_ms": round(elapsed_ms, 2),
                "file_api_calls": file_api_calls,
                "file_cache_hits": file_cache_hits,
                "llm_bucket": llm_bucket,
                "job_metrics": job.metrics_json,
            }
        )
        file_results.append(entry)
        processed_count += 1
        if expected_status == "completed":
            latencies_ms.append(elapsed_ms)
            latencies_by_cat.setdefault(category, []).append(elapsed_ms)
            if llm_bucket == "live_llm":
                latencies_live_llm_ms.append(elapsed_ms)
            elif llm_bucket == "cached_llm":
                latencies_cached_llm_ms.append(elapsed_ms)
            else:
                latencies_no_llm_ms.append(elapsed_ms)
        print(
            f"[{updated_sf.status.upper():<7}] {fname} -> "
            f"{len(recs)} rec(s) ({elapsed_ms:.0f}ms, calls={cached_client.api_calls}, hits={cached_client.cache_hits})"
        )

    # Second pass: score records AFTER all files have been cross-checked against each other
    for entry in file_results:
        fname = entry["filename"]
        meta = files_map[fname]
        expected_docs = meta.get("documents", [])
        if fname not in records_by_file:
            continue
        _sf, recs = records_by_file[fname]
        rec_dicts = [_record_to_dict(session, r) for r in recs]
        entry["records"] = rec_dicts

        if not expected_docs:
            continue

        actual_issues_file: set[str] = set()
        for rd in rec_dicts:
            actual_issues_file.update(rd["issue_codes"])
        exp_issues_file = set(meta.get("expected_issues", []))

        for code in exp_issues_file:
            if code in actual_issues_file:
                issue_tp[code] += 1
            else:
                issue_fn[code] += 1
        for code in actual_issues_file:
            if code not in exp_issues_file and code != "UNMATCHED_RECORD":
                issue_fp[code] += 1

        # Match records in order (or by segment_index) against expected docs
        for idx, exp in enumerate(expected_docs):
            if idx >= len(rec_dicts):
                for f in HEADER_FIELDS:
                    field_total[f] += 1
                li_fn += len(exp.get("line_items", []))
                continue
            act = rec_dicts[idx]
            mismatches: dict[str, dict[str, Any]] = {}
            for f in HEADER_FIELDS:
                field_total[f] += 1
                if _field_matches(f, exp.get(f), act.get(f)):
                    field_correct[f] += 1
                else:
                    mismatches[f] = {"expected": exp.get(f), "actual": act.get(f)}
            act["mismatches"] = mismatches

            # Only score line items for sources that carry line items (PDFs, images, template sheet)
            if meta.get("category") not in {"spreadsheet_xlsx", "spreadsheet_csv", "spreadsheet_xls"}:
                tp, fp, fn = _score_line_items(exp.get("line_items", []), act.get("line_items", []))
                li_tp += tp
                li_fp += fp
                li_fn += fn

    # Aggregate metrics
    valid_entries = [e for e in file_results if e["expected_status"] == "completed"]
    corrupt_entries = [e for e in file_results if e["expected_status"] in {"failed", "rejected"}]
    valid_ok = sum(1 for e in valid_entries if e["actual_status"] == "completed")
    valid_fail = len(valid_entries) - valid_ok
    corrupt_caught = sum(
        1 for e in corrupt_entries if e["actual_status"] in {"failed", "rejected"}
    )

    field_accuracy = {
        f: {
            "correct": field_correct[f],
            "total": field_total[f],
            "accuracy_pct": round(100.0 * field_correct[f] / field_total[f], 2)
            if field_total[f] > 0
            else None,
        }
        for f in HEADER_FIELDS
    }
    total_fc = sum(field_correct.values())
    total_ft = sum(field_total.values())

    li_prec = round(100.0 * li_tp / (li_tp + li_fp), 2) if (li_tp + li_fp) > 0 else None
    li_rec = round(100.0 * li_tp / (li_tp + li_fn), 2) if (li_tp + li_fn) > 0 else None
    li_f1 = (
        round(2 * li_prec * li_rec / (li_prec + li_rec), 2)
        if li_prec is not None and li_rec is not None and (li_prec + li_rec) > 0
        else None
    )

    all_issue_codes = sorted(set(issue_tp.keys()) | set(issue_fp.keys()) | set(issue_fn.keys()))
    error_detection = {
        code: {
            "tp": issue_tp[code],
            "fp": issue_fp[code],
            "fn": issue_fn[code],
        }
        for code in all_issue_codes
    }
    planted_total = sum(issue_tp.values()) + sum(issue_fn.values())
    planted_detected = sum(issue_tp.values())

    def _latency_stats(vals: list[float]) -> dict[str, Any]:
        return {
            "count": len(vals),
            "median_ms": _percentile(vals, 50),
            "p95_ms": _percentile(vals, 95),
            "min_ms": round(min(vals), 2) if vals else None,
            "max_ms": round(max(vals), 2) if vals else None,
        }

    summary = {
        "synthetic_data": True,
        "gemini_model": settings.gemini_model,
        "gemini_vision_model": settings.effective_vision_model,
        "request_delay_seconds": settings.gemini_request_delay_seconds,
        "quota_stopped": quota_stopped or cached_client.quota_stopped,
        "quota_error": cached_client.quota_error,
        "files_attempted": len(file_results),
        "files_in_manifest": len(files_map),
        "api_calls_made": cached_client.api_calls,
        "cache_hits": cached_client.cache_hits,
        "valid_files": {
            "total": len(valid_entries),
            "succeeded": valid_ok,
            "failed": valid_fail,
            "success_rate_pct": round(100.0 * valid_ok / len(valid_entries), 2)
            if valid_entries
            else None,
            "failure_rate_pct": round(100.0 * valid_fail / len(valid_entries), 2)
            if valid_entries
            else None,
        },
        "corrupt_files": {
            "total": len(corrupt_entries),
            "caught": corrupt_caught,
            "catch_rate_pct": round(100.0 * corrupt_caught / len(corrupt_entries), 2)
            if corrupt_entries
            else None,
        },
        "overall_field_accuracy": {
            "correct": total_fc,
            "total": total_ft,
            "accuracy_pct": round(100.0 * total_fc / total_ft, 2) if total_ft > 0 else None,
        },
        "field_accuracy": field_accuracy,
        "line_items": {
            "tp": li_tp,
            "fp": li_fp,
            "fn": li_fn,
            "precision_pct": li_prec,
            "recall_pct": li_rec,
            "f1_pct": li_f1,
        },
        "planted_errors": {
            "detected": planted_detected,
            "planted": planted_total,
            "recall_pct": round(100.0 * planted_detected / planted_total, 2)
            if planted_total > 0
            else None,
        },
        "error_detection": error_detection,
        "latency_ms": {
            **_latency_stats(latencies_ms),
            "live_llm": _latency_stats(latencies_live_llm_ms),
            "cached_llm": _latency_stats(latencies_cached_llm_ms),
            "no_llm_spreadsheet": _latency_stats(latencies_no_llm_ms),
            "by_category": {
                cat: {
                    "count": len(vals),
                    "median_ms": _percentile(vals, 50),
                    "p95_ms": _percentile(vals, 95),
                }
                for cat, vals in sorted(latencies_by_cat.items())
            },
        },
        "files": file_results,
    }

    RESULTS_PATH.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "files"}, indent=2))
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--delay", type=float, default=None, help="Override request delay seconds")
    parser.add_argument("--max-files", type=int, default=None, help="Limit number of eval files")
    parser.add_argument("--bench-1000", action="store_true", help="Benchmark the 1,000-page PDF")
    parser.add_argument("--eval", action="store_true", help="Run the labeled evaluation")
    args = parser.parse_args()

    if args.eval or not args.bench_1000:
        run_evaluation(delay_override=args.delay, max_files=args.max_files)
    if args.bench_1000:
        run_benchmark_1000(BENCH_PATH)


if __name__ == "__main__":
    main()
