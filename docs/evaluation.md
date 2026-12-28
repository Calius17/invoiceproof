# invoiceproof — Evaluation Report

> **Synthetic Data Disclosure:** Every invoice, receipt, supplier, customer, amount, and file in `eval_data/` (including `bench_1000_pages.pdf`) is **synthetically generated** by [scripts/generate_eval_data.py](file:///d:/Work/invoiceproof/scripts/generate_eval_data.py) with a fixed seed (`20261228`). All company names and figures are invented. Neither `samples/expected.json` nor `eval_data/expected.json` was modified during bug fixing or re-evaluation.

---

## 1. Method

### 1.1 Dataset (`eval_data/`)
- **42 evaluation files** yielding **48 labeled invoices and receipts** plus **5 corrupted/invalid files**, with ground truth in [eval_data/expected.json](file:///d:/Work/invoiceproof/eval_data/expected.json) (reference date `2026-12-28`).
- **All 7 supported formats:** digital `PDF` (including 1 multi-invoice 6-page PDF splitting into 4 segments), scanned `PDF`, `JPG`, `PNG`, single-frame and multi-frame `TIFF`, multi-sheet and template `XLSX`, legacy `XLS`, and `CSV`.
- **Varied layouts & currencies:** `classic`, `modern`, `receipt` (thermal style, including receipts without invoice number or customer name), `detailed` (with `Discount` printed as negative e.g. `-50.00` and `Shipping`), and `letter`, across `Courier`, `Helvetica`, and `Times-Roman` PDFs and `USD`, `EUR`, `GBP`, `BDT`.
- **Poor images (9 files, 10 records):** rotated, skewed, blurred, noisy, low-contrast, uneven shadow gradient, and low-quality JPEG scans.
- **13 planted validation/cross-check errors across 11 files:** `TOTAL_MATH_MISMATCH` (4), `FUTURE_DATE` (2), `MISSING_REQUIRED_FIELD` (2), `LINE_ITEM_MATH_MISMATCH` (1), `LINE_SUM_MISMATCH` (1), `IMPOSSIBLE_DATE` (1), `DUPLICATE_INVOICE` (1), and `CROSSCHECK_MISMATCH` (1).
- **Corrupted/invalid files (5):** truncated PDF, `.exe` (`MZ`) renamed to `.pdf`, zero-byte CSV, corrupted PNG, and non-ZIP `.xlsx`.
- **Separate 1,000-page benchmark PDF:** `eval_data/bench_1000_pages.pdf` (`724,087` bytes, 1,000 digital pages representing 500 two-page invoices with `Page 1 of 2` / `Page 2 of 2`).

### 1.2 Execution, Caching, and Bug-Fix Re-Evaluation
- **Automated offline tests:** `docker compose exec -T api pytest -v --tb=short` (never calls the real Gemini API; uses `FakeGenAIClient` and mocked SDK objects). Full output saved to [docs/test_results.txt](file:///d:/Work/invoiceproof/docs/test_results.txt).
- **Live evaluation pipeline:** [scripts/evaluate.py](file:///d:/Work/invoiceproof/scripts/evaluate.py) runs upload signature validation (`validate_file_signature`), parsing, OCR, splitting, Gemini extraction (`gemini-3.5-flash-lite` for both text and vision), validation, and cross-checking inside an isolated in-memory SQLite database.
- **Caching & rate limits:** Responses are cached after every Gemini call in `eval_data/eval_cache.json` (keyed by model + prompt + image SHA-256).
  - **Before — Live Run 1 (`--delay 1.0`):** Completed **14 live files** (`01–14`) before hitting the Gemini free-tier `15 RPM` limit (`429 RESOURCE_EXHAUSTED` on file 15). All 14 responses were saved to cache.
  - **Before — Live Run 2 (`--delay 4.5`):** Reused the 14 cache hits, executed **24 new live API calls** across the remaining 20 LLM-backed files (`15–30`, `32`, `35–37`), handled transient `503 UNAVAILABLE` spikes with backoff, and completed **42/42 files (48/48 records)** (`quota_stopped: false`). Snapshot saved to `eval_data/eval_results_before.json`.
  - **After — Post-Fix Re-Evaluation:** After fixing the three bugs found during testing/evaluation (without modifying `app/prompts/extraction.md` or any `expected.json`), all 38 cached Gemini responses remained valid (`0` new API calls, `38` cache hits), and the full parsing, coercion, validation, and cross-checking pipeline was re-executed end-to-end across all 42 files (`eval_data/eval_results.json`).

---

## 2. Automated Test Suite Results

From [docs/test_results.txt](file:///d:/Work/invoiceproof/docs/test_results.txt) (inside `invoiceproof-api-1`, Python `3.12.16`, `pytest 8.4.2`):

| Run | Result | Duration | Notes |
|---|---|---:|---|
| Before fixes | `167 passed, 1 warning` | 41.70s | Added 32 gap tests in `tests/test_gaps.py` |
| **After fixes** | **`170 passed, 1 warning`** | **45.31s** | Added 3 failing-first regression tests in `tests/test_gaps.py`, then fixed all 3 bugs |

### Three Bugs Fixed (Root Causes & Minimal General Fixes)
1. **Negative printed discount (`Discount: -50.00`):**
   - *Root cause:* Gemini copied `"-50.00"` literally; `coerce_llm_result` and `_parse_ledger_sheet` stored it negative, causing `check_bad_numbers` to emit `BAD_NUMBER`, `check_total_math` to compute `subtotal + tax + shipping - (-50.00)` (false `TOTAL_MATH_MISMATCH`), and `check_values_in_source_text` to check `{val, abs(val)}` instead of `{val, -val}`.
   - *Fix:* Normalize negative `discount` to `abs(discount)` in `app/extraction/extractor.py`, `app/parsing/spreadsheet.py`, and `app/api/records.py`; in `app/validation/rules.py`, allow signed `discount` in `check_bad_numbers`, use `abs(record.discount)` in `check_total_math`, and check `{val, -val}` in `check_values_in_source_text`.
2. **Impossible date (`2026-02-30`) losing validation errors after cross-check:**
   - *Root cause:* In `app/validation/service.py`, `_persist_issues_for_record` ran Core `delete(ValidationIssue)` + `session.add(ValidationIssue(record_id=record.id, ...))` without expiring `record.validation_issues`. Because `app/db.py` uses `expire_on_commit=False` and `Record.source_file` ↔ `SourceFile.records` forms a reference cycle keeping `Record` alive in the session identity map until cyclic GC, a subsequent `validate_and_crosscheck_source_file` query with `selectinload(Record.validation_issues)` (without `populate_existing=True`) reused the stale empty `rec.validation_issues == []` list and overwrote the DB rows with `[] + relational_issues` whenever relational issues changed (e.g., when the first spreadsheet arrived and added `UNMATCHED_RECORD`).
   - *Fix:* In `app/validation/service.py`, flush and call `session.expire(record, ["validation_issues"])` in `_persist_issues_for_record`, add `.execution_options(populate_existing=True)` on the `select(Record)` queries in `validate_and_crosscheck_source_file` and `revalidate_and_crosscheck_record`, and include `BAD_NUMBER`, `LINE_SUM_MISMATCH`, and `IMPOSSIBLE_DATE` in manual-correction revalidation exclusions.
3. **Spreadsheet footer with `"Total"` in the `Invoice No` column:**
   - *Root cause:* `_is_summary_footer_row` in `app/parsing/spreadsheet.py` only skipped rows whose `invoice_number` cell was blank, so `"Total,,,250.00,"` or `"Grand Total:,,,250.00,"` in column 0 (`Invoice No`) was parsed as a fake invoice record.
   - *Fix:* Strip trailing `:` from summary tokens and also skip when `cells[inv_col]` itself matches `SUMMARY_ROW_TOKENS`, while preserving legitimate rows (such as a supplier named `"Total"` paired with a real invoice number).

---

## 3. Before vs. After Evaluation Results

### 3.1 Headline Comparison (`eval_data/eval_results_before.json` vs `eval_data/eval_results.json`)

| Metric | Before Fixes | After Fixes | Delta |
|---|---:|---:|---:|
| Valid files succeeded / failed | 37 / 0 (100.0% / 0.0%) | **37 / 0 (100.0% / 0.0%)** | — |
| Corrupted/invalid files caught | 5 / 5 (100.0%) | **5 / 5 (100.0%)** | — |
| Labeled records extracted | 48 / 48 | **48 / 48** | — |
| Overall header field accuracy | 525 / 528 (99.43%) | **527 / 528 (99.81%)** | **+2 fields (+0.38 pp)** |
| `discount` field accuracy | 46 / 48 (95.83%) | **48 / 48 (100.00%)** | **+2 (+4.17 pp)** |
| Line-item precision / recall / F1 | 100.0% / 100.0% / 100.0% (101 TP) | **100.0% / 100.0% / 100.0% (101 TP)** | — |
| **Planted errors detected / planted** | **12 / 13 (92.31%)** | **13 / 13 (100.00%)** | **+1 (+7.69 pp)** |
| False-positive `BAD_NUMBER` | 2 | **0** | **-2** |
| False-positive `TOTAL_MATH_MISMATCH` | 2 | **0** | **-2** |
| Automated offline `pytest` suite | 167 passed | **170 passed** | **+3 regression tests** |

### 3.2 Field-by-Field Accuracy (48 Labeled Records)

| Field | Before | After |
|---|---:|---:|
| `document_type` | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `invoice_number` | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `invoice_date` | 47 / 48 (97.92%) | **47 / 48 (97.92%)** |
| `supplier_name` | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `customer_name` | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `currency` | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `subtotal` | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `tax` | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `discount` | 46 / 48 (95.83%) | **48 / 48 (100.00%)** |
| `shipping` | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `total` | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| **Overall** | **525 / 528 (99.43%)** | **527 / 528 (99.81%)** |

The single remaining field mismatch (`invoice_date` on `19_err_impossible_date.pdf`) is expected behavior: the file prints the invalid calendar date `"2026-02-30"`, which is stored in `invoice_date_raw` while `invoice_date` stays `null` rather than inventing a valid date.

### 3.3 Planted Errors Detected Out of Planted (`13 / 13` After Fixes)

| Planted Issue Code | Planted | Detected (Before) | Detected (After) | Other Occurrences (After) |
|---|---:|---:|---:|---|
| `TOTAL_MATH_MISMATCH` | 4 | 4 | **4** | 0 FP (was 2 FP before fix) |
| `FUTURE_DATE` | 2 | 2 | **2** | 0 FP |
| `MISSING_REQUIRED_FIELD` | 2 | 2 | **2** | +1 on `19_err_impossible_date.pdf` (expected: `invoice_date` is `null` on an invoice whose date is `2026-02-30`) |
| `LINE_ITEM_MATH_MISMATCH` | 1 | 1 | **1** | 0 FP |
| `LINE_SUM_MISMATCH` | 1 | 1 | **1** | 0 FP |
| `IMPOSSIBLE_DATE` | 1 | 0 | **1** | 0 FP (fixed Bug 2) |
| `DUPLICATE_INVOICE` | 1 | 1 | **1** | +1 on counterpart `01_inv_classic_usd.pdf` (expected bidirectional flagging) |
| `CROSSCHECK_MISMATCH` | 1 | 1 | **1** | +1 on counterpart `05_inv_classic_cross_pdf.pdf` (expected bidirectional flagging) |
| **Total Planted Errors** | **13** | **12 / 13 (92.31%)** | **13 / 13 (100.00%)** | — |

Non-planted codes observed after fixes:
- `BAD_NUMBER`: **0** (down from 2 FP before Bug 1 fix).
- `VALUE_NOT_IN_SOURCE`: **9** non-blocking warnings across the 9 poor-image files (`10/10` poor-image records routed to `gemini_vision`), where vision corrected raw Tesseract OCR noise; **0** on digital PDFs (including `03_inv_detailed_gbp.pdf` and `07_inv_detailed_usd.pdf` with printed negative discounts).
- Corrupted/invalid files caught: **5 / 5 (100.0%)** — `38_corrupt_truncated.pdf` (`CORRUPT_FILE`), `39_corrupt_renamed_exe.pdf` (`UNSUPPORTED_FILE_TYPE`), `40_corrupt_empty.csv` (`EMPTY_FILE`), `41_corrupt_bad_image.png` (`CORRUPT_FILE`), `42_corrupt_bad_xlsx.xlsx` (`UNSUPPORTED_FILE_TYPE`).

### 3.4 Processing Time: Live Calls vs. Cache Hits vs. No-LLM Spreadsheets

Live Gemini latency and cached-run latency are reported **separately** so cache hits never distort live API timing:

#### A. Live Gemini Calls (Uncached, 34 LLM-Backed Files Across Run 1 + Run 2)

| Subset | Files | Median (ms) | p95 (ms) | Min (ms) | Max (ms) | Notes |
|---|---:|---:|---:|---:|---:|---|
| **All Live LLM files (Run 1 + Run 2)** | **34** | **4,338.62** | **11,275.45** | 1,484.00 | 18,890.93 | Combines Run 1 (`n=14`, `--delay 1.0`) + Run 2 (`n=20`, `--delay 4.5`) |
| Run 1 Live (`--delay 1.0`, files `01–14`) | 14 | 2,216.00 | 5,340.35 | 1,484.00 | 6,667.00 | Includes two `503` retries + one `429` retry before quota stop |
| Run 2 Live (`--delay 4.5`, files `15–30, 32, 35–37`) | 20 | 6,074.81 | 12,426.10 | 1,909.00 | 18,890.93 | Includes pacing delay (`4.5s`) + two `503` retries |
| — `digital_pdf_clean` (live) | 15 | 2,754.00 | 5,966.49 | — | — | 12 from Run 1 + 3 from Run 2 |
| — `planted_error` (live) | 8 | 4,439.99 | 9,378.85 | — | — | 2 from Run 1 + 6 from Run 2 |
| — `poor_image` (live, OCR + `gemini_vision`) | 9 | 6,633.33 | 10,886.09 | — | — | All 9 live in Run 2 (`30_multiframe_scan.tiff` = 2 pages) |
| — `multi_invoice_pdf` (live, 4 segments) | 1 | 18,890.93 | 18,890.93 | — | — | 6 pages → 4 paced Gemini calls |
| — `spreadsheet_template` (live, `gemini_text`) | 1 | 4,227.77 | 4,227.77 | — | — | Free-form single-invoice XLSX |

#### B. Cache Hits (Post-Fix Re-Run, 34 LLM-Backed Files, 38 Cache Hits, 0 API Calls)

| Subset | Files | Median (ms) | p95 (ms) | Min (ms) | Max (ms) | Notes |
|---|---:|---:|---:|---:|---:|---|
| **All Cached LLM files (After run)** | **34** | **195.10** | **3,170.08** | 121.02 | 6,213.21 | Local parsing/OCR/validation/cross-check only (`0` network calls) |
| — Cached digital PDFs (`digital_pdf_clean`) | 15 | 166.05 | 268.71 | — | — | Local `pdfplumber` + validation + cross-check |
| — Cached poor images (`poor_image`) | 9 | 2,839.85 | 5,000.60 | — | — | Still runs full local OpenCV + Tesseract OCR + PNG vision render |
| — Cached `multi_invoice_pdf` (4 segments) | 1 | 331.14 | 331.14 | — | — | 6 pages parsed + split + 4 cached extractions |
| — Run 2 cached subset (Before, `01–14`) | 14 | 177.25 | 210.91 | — | — | Local time for the 14 files cached from Run 1 |

#### C. Deterministic Ledger Spreadsheets (0 LLM Calls Ever)

| Run | Files | Median (ms) | p95 (ms) | Min (ms) | Max (ms) | Notes |
|---|---:|---:|---:|---:|---:|---|
| Before (Run 2) | 3 | 161.71 | 178.09 | 156.77 | 179.91 | `31_register_multisheet.xlsx`, `33_register.csv`, `34_legacy_register.xls` |
| **After (Post-fix)** | **3** | **129.63** | **334.46** | **124.14** | **357.22** | Same 3 ledger files (`0` Gemini calls) |

---

## 4. 1,000-Page PDF Benchmark (`eval_data/bench_1000_results.json`)

> **Important Scope Disclosure:** This benchmark measures **local parsing (`pdfplumber`, `window_pages=25`) and deterministic page splitting of 1,000 digital pages ONLY**. It makes **zero LLM calls**, runs **no AI extraction**, and runs **no OCR** (all 1,000 pages contain embedded digital text).

| Metric | Measured |
|---|---|
| File | `eval_data/bench_1000_pages.pdf` (`724,087` bytes) |
| Pages | `1,000` (`1,000` digital, `0` OCR) |
| Segments found / expected | **500 / 500** (100% exact split) |
| Local windowed parsing (`pdfplumber`, window=25) | **64.411 s** |
| Local deterministic splitting | **0.092 s** |
| Total local wall-clock time (parse + split only) | **64.503 s** |
| Local throughput | **15.5 pages/s** |
| Peak RSS memory | **199.84 MB** |

End-to-end processing of 500 extracted invoices with live Gemini calls would be dominated by API rate limits and per-call latency (e.g., at 15 RPM free-tier pacing, 500 extraction calls alone require ≥ 33.3 minutes, and scanned pages requiring local Tesseract OCR would add roughly 2–3 seconds per scanned page based on the cached `poor_image` timings above).

---

## 5. Remaining Limits & Operational Considerations

1. **Free-tier Gemini rate limit (`15 RPM`) & `503` spikes:** Run 1 hit `429 RESOURCE_EXHAUSTED` after 14 calls at `--delay 1.0`. Pacing at `--delay 4.5` avoided `429`, while occasional `503 UNAVAILABLE` spikes were absorbed by exponential backoff retries. High-volume production workloads require a paid Gemini tier.
2. **Synthetic dataset limitations:** Although `eval_data/` spans all 7 formats, 5 layouts, 4 currencies, planted errors, and degraded image filters, all files are programmatically generated from clean digital fonts. Real-world camera photos, crumpled thermal receipts, handwriting, complex multi-column tables, non-English scripts, and merged-cell Excel forms will exhibit lower extraction accuracy and higher OCR/vision fallback rates.
3. **Vision fallback warnings:** On poor-image documents where `gemini_vision` corrects OCR errors, `VALUE_NOT_IN_SOURCE` emits a non-blocking warning because the corrected value differs from the noisy Tesseract text. This is intentional auditability rather than a failure, and does not trigger `needs_review` on its own.
