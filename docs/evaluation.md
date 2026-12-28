# invoiceproof — Evaluation Report

> **Synthetic & Non-Held-Out Data Disclosure:** Every invoice, receipt, supplier, customer, amount, and file in `eval_data/` (including `bench_1000_pages.pdf`) is **synthetically generated** by [scripts/generate_eval_data.py](file:///d:/Work/invoiceproof/scripts/generate_eval_data.py) with a fixed seed (`20261228`). This dataset is **not held out** — it was used during development to find and fix bugs and verify validation rules. Real-world documents will exhibit lower accuracy. Neither `samples/expected.json` nor `eval_data/expected.json` was modified during bug fixing or re-evaluation.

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

### 1.2 Execution History, Caching, and Re-Evaluation
- **Live evaluation pipeline:** [scripts/evaluate.py](file:///d:/Work/invoiceproof/scripts/evaluate.py) runs upload signature validation (`validate_file_signature`), parsing, OCR, splitting, Gemini extraction (`gemini-3.5-flash-lite` for both text and vision), validation, and cross-checking inside an isolated in-memory SQLite database.
- **Caching & rate limits:** Responses are cached after every Gemini call in `eval_data/eval_cache.json` (keyed by model + `system_instruction` + prompt + image SHA-256).
  1. **Run 1 + Run 2 (Before Bug Fixes):** Run 1 (`--delay 1.0`) completed 14 live files before hitting the free-tier 15 RPM limit (`429`). Run 2 (`--delay 4.5`) reused those 14 cache hits and ran 24 new live API calls to complete 42/42 files (`eval_data/eval_results_before.json`).
  2. **Cached Re-Run (After Bug Fixes, Before Prompt/Validation Refactor):** All 38 cached responses were valid (`0` new API calls), confirming the 3 bug fixes raised accuracy to `527/528` and planted errors to `13/13` (`eval_data/eval_results_pre_prompt_change.json`).
  3. **Latest Live Re-Run (After `system_instruction` Separation & Targeted Validation):** Because `app/prompts/extraction.md` and extraction/validation code changed in commits `0c3c5d7` and `27df149`, all 38 cache keys invalidated. Running `scripts/evaluate.py --eval --delay 4.5` executed **38/38 fresh live Gemini calls (`0` cache hits, `quota_stopped: false`)** across all 42 files, absorbing one transient `503 UNAVAILABLE` spike on `24_poor_inv_skewed.png` with `1.74s` exponential backoff (`eval_data/eval_results.json`).

---

## 2. Automated Test Suite Results

Latest offline `pytest` suite (never calls the real Gemini API; uses `FakeGenAIClient` and mocked SDK objects):

| Run | Result | Duration | Notes |
|---|---|---:|---|
| Before bug fixes | `167 passed, 1 warning` | 41.70s | Added 32 gap tests in `tests/test_gaps.py` |
| After 3 bug fixes ([docs/test_results.txt](test_results.txt)) | `170 passed, 1 warning` | 45.31s | Added 3 regression tests in `tests/test_gaps.py` |
| After security hardening (`0c3c5d7`) | `179 passed, 1 skipped` | 39.42s | Added 10 regression tests in `tests/test_security_and_bugfixes.py` (`eval_data/21_multi_invoices.pdf` not in container image) |
| **After targeted candidate validation (`27df149`)** | **`186 passed, 1 skipped`** | **57.19s** | Added `tests/test_targeted_validation.py` |

### Three Bugs Fixed During Initial Evaluation
1. **Negative printed discount (`Discount: -50.00`):** Normalized negative `discount` to `abs(discount)` in `app/extraction/extractor.py`, `app/parsing/spreadsheet.py`, and `app/api/records.py`; allowed signed `discount` in `check_bad_numbers`, used `abs(record.discount)` in `check_total_math`, and checked `{val, -val}` in `check_values_in_source_text`.
2. **Impossible date (`2026-02-30`) losing validation errors after cross-check:** Expired `record.validation_issues` after Core delete/re-insert in `_persist_issues_for_record` and added `.execution_options(populate_existing=True)` on `select(Record)` queries in `app/validation/service.py`.
3. **Spreadsheet footer with `"Total"` in the `Invoice No` column:** Updated `_is_summary_footer_row` in `app/parsing/spreadsheet.py` to strip trailing `:` and skip when `cells[inv_col]` itself matches `SUMMARY_ROW_TOKENS`.

---

## 3. Evaluation Results Across All Runs

### 3.1 Headline Comparison (Keeping Earlier Numbers)

| Metric | Before Fixes (`eval_results_before.json`) | After Fixes, Cached (`eval_results_pre_prompt_change.json`) | **Latest Live Re-Run (`eval_results.json`)** |
|---|---:|---:|---:|
| Live Gemini calls / cache hits | 38 live (Run 1+2) / 0 | 0 live / 38 cached | **38 live / 0 cached** |
| Quota stopped | No | No | **No** |
| Valid files succeeded / failed | 37 / 0 (100.0%) | 37 / 0 (100.0%) | **37 / 0 (100.0% / 0.0%)** |
| Corrupted/invalid files caught | 5 / 5 (100.0%) | 5 / 5 (100.0%) | **5 / 5 (100.0%)** |
| Labeled records extracted | 48 / 48 | 48 / 48 | **48 / 48** |
| Overall header field accuracy | 525 / 528 (99.43%) | 527 / 528 (99.81%) | **527 / 528 (99.81%)** |
| `discount` field accuracy | 46 / 48 (95.83%) | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| Line-item precision / recall / F1 | 100.0% (101 TP) | 100.0% (101 TP) | **100.0% / 100.0% / 100.0% (101 TP)** |
| **Planted errors detected / planted** | **12 / 13 (92.31%)** | **13 / 13 (100.00%)** | **13 / 13 (100.00%)** |
| False-positive `BAD_NUMBER` | 2 | 0 | **0** |
| False-positive `TOTAL_MATH_MISMATCH` | 2 | 0 | **0** |

### 3.2 Field-by-Field Accuracy (48 Labeled Records)

| Field | Before Fixes | After Fixes (Cached) | **Latest Live Re-Run** |
|---|---:|---:|---:|
| `document_type` | 48 / 48 (100.00%) | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `invoice_number` | 48 / 48 (100.00%) | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `invoice_date` | 47 / 48 (97.92%) | 47 / 48 (97.92%) | **47 / 48 (97.92%)** |
| `supplier_name` | 48 / 48 (100.00%) | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `customer_name` | 48 / 48 (100.00%) | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `currency` | 48 / 48 (100.00%) | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `subtotal` | 48 / 48 (100.00%) | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `tax` | 48 / 48 (100.00%) | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `discount` | 46 / 48 (95.83%) | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `shipping` | 48 / 48 (100.00%) | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| `total` | 48 / 48 (100.00%) | 48 / 48 (100.00%) | **48 / 48 (100.00%)** |
| **Overall** | **525 / 528 (99.43%)** | **527 / 528 (99.81%)** | **527 / 528 (99.81%)** |

The single non-matching field (`invoice_date` on `19_err_impossible_date.pdf`) is expected: the document prints the invalid calendar date `"2026-02-30"`, which is preserved in `invoice_date_raw` while `invoice_date` stays `null`.

### 3.3 Planted Errors Detected (`13 / 13` in Latest Live Re-Run)

| Planted Issue Code | Planted | Before Fixes | After Fixes (Cached) | **Latest Live Re-Run** | Other Occurrences (Latest) |
|---|---:|---:|---:|---:|---|
| `TOTAL_MATH_MISMATCH` | 4 | 4 | 4 | **4** | 0 FP (was 2 FP before fixes) |
| `FUTURE_DATE` | 2 | 2 | 2 | **2** | 0 FP |
| `MISSING_REQUIRED_FIELD` | 2 | 2 | 2 | **2** | +1 on `19_err_impossible_date.pdf` (expected: `invoice_date` is `null`) |
| `LINE_ITEM_MATH_MISMATCH` | 1 | 1 | 1 | **1** | 0 FP |
| `LINE_SUM_MISMATCH` | 1 | 1 | 1 | **1** | 0 FP |
| `IMPOSSIBLE_DATE` | 1 | 0 | 1 | **1** | 0 FP |
| `DUPLICATE_INVOICE` | 1 | 1 | 1 | **1** | +1 on counterpart `01_inv_classic_usd.pdf` (bidirectional flagging) |
| `CROSSCHECK_MISMATCH` | 1 | 1 | 1 | **1** | +1 on counterpart `05_inv_classic_cross_pdf.pdf` (bidirectional flagging) |
| **Total Planted Errors** | **13** | **12 / 13 (92.31%)** | **13 / 13 (100.00%)** | **13 / 13 (100.00%)** | — |

Non-planted codes observed in the latest live re-run:
- `BAD_NUMBER`: **0** (down from 2 FP before Bug 1 fix).
- `VALUE_NOT_IN_SOURCE`: **9** warnings across the 9 poor-image files (`gemini_vision` corrected noisy Tesseract OCR text; note that after commit `0c3c5d7`, unverified `total` or `supplier_name` on vision-extracted records also sets `needs_review = True`).
- Corrupted/invalid files caught: **5 / 5 (100.0%)** — `38_corrupt_truncated.pdf` (`CORRUPT_FILE`), `39_corrupt_renamed_exe.pdf` (`UNSUPPORTED_FILE_TYPE`), `40_corrupt_empty.csv` (`EMPTY_FILE`), `41_corrupt_bad_image.png` (`CORRUPT_FILE`), `42_corrupt_bad_xlsx.xlsx` (`UNSUPPORTED_FILE_TYPE`).

### 3.4 Processing Time: Latest Live Re-Run vs. Earlier Runs

#### A. Latest Live Re-Run (`eval_results.json`, `--delay 4.5`, 38 live calls, 0 cache hits)

| Subset | Files | Median (ms) | p95 (ms) | Min (ms) | Max (ms) |
|---|---:|---:|---:|---:|---:|
| **All valid files** | **37** | **4,675.82** | **11,040.85** | 49.69 | 17,721.64 |
| **Live LLM files** | **34** | **5,016.15** | **11,709.31** | 2,081.85 | 17,721.64 |
| **No-LLM ledger spreadsheets** | **3** | **68.28** | **104.74** | 49.69 | 108.79 |
| — `digital_pdf_clean` | 15 | 4,421.54 | 5,150.78 | — | — |
| — `planted_error` | 8 | 4,804.76 | 5,379.65 | — | — |
| — `poor_image` (OCR + `gemini_vision`) | 9 | 7,662.46 | 12,823.40 | — | — |
| — `multi_invoice_pdf` (6 pages → 4 segments) | 1 | 17,721.64 | 17,721.64 | — | — |
| — `spreadsheet_template` (`gemini_text`) | 1 | 2,737.42 | 2,737.42 | — | — |
| — `spreadsheet_xlsx` (ledger, 0 LLM calls) | 1 | 108.79 | 108.79 | — | — |
| — `spreadsheet_xls` (ledger, 0 LLM calls) | 1 | 68.28 | 68.28 | — | — |
| — `spreadsheet_csv` (ledger, 0 LLM calls) | 1 | 49.69 | 49.69 | — | — |

*(Note: `24_poor_inv_skewed.png` hit one transient `503 UNAVAILABLE` and succeeded after `1.74s` backoff, totaling `10,150 ms`.)*

#### B. Earlier Latency Runs (Kept for Reference)

| Run | Subset | Files | Median (ms) | p95 (ms) |
|---|---|---:|---:|---:|
| Before Fixes (Run 1 + Run 2) | Live LLM (`n=14` @ `1.0s` + `n=20` @ `4.5s`) | 34 | 4,338.62 | 11,275.45 |
| Before Fixes (Run 2) | No-LLM ledger spreadsheets | 3 | 161.71 | 178.09 |
| After Fixes (Cached) | Cached LLM re-run (`0` network calls) | 34 | 195.10 | 3,170.08 |
| After Fixes (Cached) | No-LLM ledger spreadsheets | 3 | 129.63 | 334.46 |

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

End-to-end processing of 500 extracted invoices with live Gemini calls would be dominated by API rate limits and per-call latency (e.g., at 15 RPM free-tier pacing, 500 extraction calls alone require ≥ 33.3 minutes, and scanned pages requiring local Tesseract OCR add roughly 2–3 seconds per scanned page).

---

## 5. 5,000-Record Targeted Validation Benchmark

Measured in a separate throwaway PostgreSQL 16 database (`scripts/benchmark_validation_5k.py`) seeded with **5,000 records**, 10,000 line items, 1,200 cross-checks, and 800 validation issues:

- `EXPLAIN (ANALYZE, COSTS OFF)` confirmed index scans (`ix_records_norm_inv_num`, `ix_records_date_total`, `ix_records_supplier_date_total`, ~0.02 ms, zero `Seq Scan on records`).
- 20-run steady-state timings (including DB commit):
  - File validation: median **21.86 ms** / p95 **30.24 ms** (mean **22.93 ms**)
  - `PATCH` re-validation: median **19.91 ms** / p95 **30.20 ms** (mean **23.31 ms**)

---

## 6. Remaining Limits

1. **Free-tier Gemini rate limit (`15 RPM`) & `503` spikes:** Pacing at `--delay 4.5` avoided `429`, while transient `503 UNAVAILABLE` spikes were absorbed by exponential backoff retries. High-volume production workloads require a paid Gemini tier.
2. **Synthetic, non-held-out dataset:** All files in `eval_data/` are programmatically generated from clean digital fonts and were used during development. Real-world camera photos, crumpled receipts, handwriting, complex multi-column tables, non-English scripts, and merged-cell Excel forms will exhibit lower extraction accuracy and higher OCR/vision fallback rates.
3. **Vision fallback warnings:** When `gemini_vision` corrects OCR errors, `VALUE_NOT_IN_SOURCE` flags values differing from the noisy Tesseract text for auditability (and triggers `needs_review` if `total` or `supplier_name` is unverified).
