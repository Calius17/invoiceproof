> **Note: Initial Plan.** This document is the **initial architecture and execution plan** written before implementation. The current code differs in several details (for example, additional migrations `0002_processing_events.py` and `0003_candidate_indexes.py`, `system_instruction` separation from `<document>` content, `defusedxml` XLSX hardening, targeted indexed candidate validation, `RQ_JOB_TIMEOUT_SECONDS=7200`, and `GEMINI_MODEL=gemini-3.5-flash-lite`). See [README.md](../README.md) for the current implementation.

# invoiceproof — Architecture & 1-Day Execution Plan

## 0. Blunt 1-Day Reality Check

`docs/task.md` describes a 5-day take-home assignment. Building, testing, evaluating, and recording it in **~1 day (~12–16 focused hours)** is achievable **only** if we cut non-essential complexity upfront and keep every module deterministic, small, and single-purpose.

**What WILL NOT fit in 1 day (cut immediately, do not attempt):**
1. **Custom vision/layout ML models (LayoutLM, Donut, YOLO table detectors)** — Too slow to integrate, tune, and package in Docker. Use `pdfplumber` for digital PDFs, OpenCV + Tesseract (`pytesseract`) for scanned pages/images, **`gemini-2.5-flash` vision fallback for low-OCR-confidence pages/images (up to a configurable per-job cap)**, and `gemini-2.5-flash` structured text extraction otherwise.
2. **Unbounded multimodal vision calls on every page of a 1,000-page PDF** — Sending all 1,000 pages as images would blow through latency and quota. Run local text/OCR first and invoke Gemini vision **only** when OCR confidence or text yield is poor, bounded by `VISION_MAX_PAGES_PER_JOB` from `.env`.
3. **Per-row LLM calls on Excel/CSV ledgers** — A 1,000-row spreadsheet would burn 1,000 LLM calls. Tabular spreadsheets use deterministic header alias mapping (`0` LLM extraction calls per row); Gemini is only called when a worksheet is a single free-form visual invoice template.
4. **Multi-invoice prompt batching & distributed Redis Lua token buckets** — Start simple: **one extraction call per invoice** (matching `app/prompts/extraction.md` 1-to-1) paced by a **fixed request delay plus retry with exponential backoff**. Add multi-invoice prompt batching later *only* if measured rate limits require it.
5. **Interactive PDF canvas / bounding-box overlay viewer in React** — Building coordinate-synced PDF/image overlays takes an entire day by itself. Instead, build a split-pane drawer showing raw segment text + highlighted `evidence` snippets on the left and the editable structured form + validation/cross-check issues on the right, plus an authenticated raw-file download button.
6. **User login screens, session management, RBAC, multi-tenancy, and WebSockets** — Keep **`X-API-Key` authentication on all endpoints except `GET /api/v1/health`**, and skip only multi-user login flows and RBAC. Use 2-second HTTP polling while jobs are active.
7. **Separate vector database service (Qdrant/Milvus/Pinecone) or Celery cluster** — Use `pgvector` inside the single PostgreSQL 16 instance and `rq` over Redis. Four backend containers (`db`, `redis`, `api`, `worker` sharing one Python image) plus `frontend`.
8. **Hand-labeling hundreds of real invoices** — Build a deterministic fixture/dataset generator (`scripts/generate_fixtures.py`) producing ~30–40 labeled ground-truth test documents across all 7 formats (digital PDFs, multi-invoice PDFs, noisy/skewed/blurry scanned images & PDFs, receipts, multi-sheet Excel ledgers, CSVs, and corrupted files), plus a synthetic 1,000-page PDF for real memory and throughput measurement.

---

## 1. Requirements & Deliverables Mapped to Modules and Verification

### 1.1 Functional & Engineering Requirements Mapping

| ID | Requirement (`docs/task.md` & `AGENTS.md`) | Module(s) | Verification Method |
|---|---|---|---|
| **R1.1** | Accept multiple `PDF`, `JPG`, `PNG`, `TIFF`, `XLSX`, `XLS`, `CSV` uploads; validate extension, magic bytes, and size limits | `app/api/files.py`, `app/parsing/sniff.py` | `pytest tests/test_api.py::test_multifile_upload_and_rejection` — upload batch of all 7 valid formats (`202 Accepted`) + `.exe` renamed to `.pdf` (`400` rejected). |
| **R1.2** | Extract text from digital PDFs without PyMuPDF | `app/parsing/pdf.py` (`pdfplumber`) | `pytest tests/test_parsing.py::test_digital_pdf_extraction` — verify exact text extracted, `extraction_method == "pdfplumber"`, and installed packages contain no `PyMuPDF`/`fitz`. |
| **R1.3** | OCR for scanned PDFs, JPG, PNG, and multi-frame TIFF; handle poor image quality via OpenCV preprocessing + **Gemini vision fallback** on low-OCR-confidence pages/images (with per-job cap) | `app/parsing/pdf.py` (`pypdfium2`), `app/parsing/ocr.py` (OpenCV + Tesseract), `app/extraction/extractor.py` | `pytest tests/test_parsing.py::test_ocr_degraded_scan_and_multiframe_tiff` + `pytest tests/test_extraction.py::test_vision_fallback_and_job_cap` — rotated/noisy scan uses OpenCV+Tesseract; heavily degraded low-confidence image triggers multimodal `Part.from_bytes` fallback up to `VISION_MAX_PAGES_PER_JOB`, then falls back to text + `LOW_OCR_CONFIDENCE` flag once capped. |
| **R1.4** | Parse structured spreadsheets (`XLSX`, `XLS`, `CSV`), including multiple worksheets and both ledger rows & single-invoice sheets | `app/parsing/spreadsheet.py` (`pandas`, `openpyxl`, `xlrd`) | `pytest tests/test_parsing.py::test_multisheet_xlsx_xls_csv` — 3-sheet workbook (ledger sheet + template sheet + empty sheet) + leading-zero CSV (`"00142"`) parsed without float corruption. |
| **R1.5** | Handle multi-page PDFs and split single files holding multiple invoices/receipts | `app/parsing/splitter.py` | `pytest tests/test_splitter.py` — 6-page PDF containing (2-page invoice + 1-page receipt + blank page + 2-page repeated-header invoice) splits into 3 segments: `[1..2]`, `[3..3]`, `[5..6]`. |
| **R1.6** | Handle corrupted, empty, truncated, or password-encrypted files gracefully without crashing worker | `app/parsing/sniff.py`, `app/parsing/pdf.py`, `app/worker/tasks.py` | `pytest tests/test_parsing.py::test_corrupted_files` — truncated PDF, zero-byte CSV, garbage `.xlsx` transition `source_files.status` to `failed` with typed `error_code`; subsequent queue jobs run normally. |
| **R2.1** | Classify `document_type` (`invoice` \| `receipt`) and extract header fields, `line_items`, `evidence`, `uncertain_fields` as structured JSON (**1 extraction call per invoice**) | `app/prompts/extraction.md`, `app/extraction/client.py`, `app/extraction/extractor.py` | `pytest tests/test_extraction.py` (using `FakeGenAIClient`, asserting 1 call per invoice) + `scripts/evaluate.py` (live Gemini) — verify schema compliance, evidence snippets, and `document_type` classification. |
| **R2.2** | Unknown/unreadable values become `null`; never hallucinate or let the LLM do math; all money is `Decimal` | `app/schemas.py`, `app/extraction/extractor.py` | `pytest tests/test_extraction.py::test_null_preservation_and_decimal_coercion` — missing tax/customer stays `None`, numbers instantiate as `Decimal`, floats rejected/converted via string. |
| **R2.3** | Untrusted file/text defense against prompt injection & XSS; **`X-API-Key` auth on all endpoints except `/api/v1/health`** | `app/api/deps.py`, `app/prompts/extraction.md`, `app/extraction/extractor.py`, `app/api/files.py` | `pytest tests/test_api.py::test_api_key_auth_enforcement` (`GET /api/v1/health` -> `200` without key; all other routes -> `401` without/wrong key, `200/202` with valid key) + `pytest tests/test_extraction.py::test_prompt_injection_boundary` (`</document>` escaped; downloads served with `nosniff` + `attachment`). |
| **R3.1** | Missing-field validation tailored to `document_type` (receipt without `invoice_number` or `customer_name` is **not** an error) | `app/validation/rules.py` | `pytest tests/test_validation.py::test_receipt_vs_invoice_required_fields` — receipt missing `invoice_number` & `customer_name` has `needs_review == False`; invoice missing `invoice_number` flags `MISSING_REQUIRED_FIELD` (`needs_review == True`). |
| **R3.2** | `Decimal` financial math checks: `qty * unit_price == amount`, `sum(items) == subtotal`, `subtotal + tax - discount + shipping == total`, negative/invalid numbers | `app/validation/rules.py` | `pytest tests/test_validation.py::test_decimal_arithmetic_rules` — `0.1 + 0.2 == 0.3` passes cleanly; `subtotal=100, tax=15, total=120` flags `TOTAL_MATH_MISMATCH` with `expected="115.00"`, `actual="120.00"`. |
| **R3.3** | Duplicate invoice detection and PDF-to-PDF & PDF-to-Excel cross-verification | `app/validation/duplicates.py`, `app/validation/crosscheck.py` | `pytest tests/test_crosscheck.py` — verifies exact duplicate PDF (`DUPLICATE_INVOICE`), conflicting revised PDF (`pdf_to_pdf` `discrepancy`), matching Excel row (`pdf_to_excel` `matched`), and mismatched Excel total (`pdf_to_excel` `discrepancy`). |
| **R4.1** | REST APIs: upload, status, extracted results, search, manual corrections, failed-job reprocessing, background RQ workers | `app/api/*.py`, `app/worker/*.py` | `pytest tests/test_api.py` — full lifecycle tests covering `POST /files`, `GET /files/{id}`, `GET /records`, `PATCH /records/{id}` (re-validates & logs revision), `POST /files/{id}/reprocess`. |
| **R5.1** | PostgreSQL + `pgvector` persistence & hybrid keyword + semantic search | `app/models.py`, `alembic/`, `app/search/embeddings.py`, `app/search/query.py` | `pytest tests/test_api.py::test_keyword_and_semantic_search` — SQL facet filters (`supplier`, `needs_review`, date/total ranges) + FTS keyword match + cosine similarity semantic retrieval via fake deterministic embeddings. |
| **R6.1** | React + Vite + TypeScript UI: API key bar, batch upload, live progress, inspect extracted fields & evidence, review flags, inline edit, search | `frontend/src/**` | `npm run build` (`tsc -b && vite build` zero errors) + manual & recorded end-to-end walkthrough against `docker compose up`. |
| **R7.1** | Scale & reliability: ~1,000 PDF pages stay within bounded RAM and API rate limits (fixed delay + backoff); env-driven models & limits; no real Gemini calls in `pytest` | `app/config.py`, `app/parsing/pdf.py`, `app/extraction/client.py` | `pytest` runs offline with `GEMINI_API_KEY=""` using `FakeGenAIClient`; `scripts/evaluate.py --bench-1000` measures actual peak RSS, call count, and wall-clock time on a 1,000-page PDF. |

### 1.2 Submission Deliverables Mapping (`docs/task.md` Deliverables 1–9)

| # | Deliverable | Artifact / Path | How Verified Before Submission |
|---|---|---|---|
| **1** | Git repository containing source code | Root Git repo, `.gitignore`, `.env.example` | `git status` clean; verify `.env`, `docs/task.md`, `docs/PROGRESS.md` are untracked (`git ls-files` check); `git grep` for leaked secrets returns empty. |
| **2** | README and setup instructions | `README.md`, `.env.example`, `docker-compose.yml` | Fresh `docker compose up --build -d` from `README.md` instructions brings up `db`, `redis`, `api`, `worker`, `frontend` and passes `GET /api/v1/health`. |
| **3** | Architecture diagram and database schema | `docs/plan.md`, `README.md` (Mermaid diagrams), `alembic/versions/0001_initial_schema.py` | `alembic upgrade head` succeeds on clean Postgres 16 + `pgvector`; `\d` matches documented tables and indexes. |
| **4** | Working backend API and frontend | `app/`, `frontend/` | Open `http://localhost:5173` (or `:3000`), enter `X-API-Key`, upload multi-format batch, inspect OpenAPI docs at `http://localhost:8000/docs`, verify edit & reprocess flows. |
| **5** | PDF, image, Excel, and CSV processing pipelines | `app/parsing/{sniff,pdf,ocr,spreadsheet,splitter}.py` | Automated tests in `tests/test_parsing.py` and `tests/test_splitter.py` covering all 7 extensions + multi-invoice + degraded scans + corrupt inputs. |
| **6** | Automated tests and test results | `tests/`, captured output in `docs/evaluation.md` | `docker compose exec api pytest -v` passes 100% with zero network access to Gemini. |
| **7** | Evaluation report with actual measured metrics | `scripts/evaluate.py` -> `docs/evaluation.md` | Run `scripts/evaluate.py` against labeled fixture dataset with live Gemini API; verify `docs/evaluation.md` replaces all planning estimates with measured field accuracy, p50/p95 latency, success/failure rate, API call counts, and 1,000-page peak RSS. |
| **8** | Recorded walkthrough of the working application | Screen recording (`walkthrough.mp4` / link in `README.md`) | Play back 3–5 min video confirming audio/video clarity covering upload, status progress, degraded-image vision fallback, Excel cross-check discrepancy, manual edit re-validation, search, and test/eval summary. |
| **9** | AI prompts and disclosure of AI-assisted development | `app/prompts/extraction.md`, "AI Prompts & Disclosure" section in `README.md` | Inspect `app/prompts/extraction.md` and `README.md` disclosure section documenting prompt design and AI coding assistant usage/verification. |

---

## 2. Folder Structure, Database Schema, and API Contract

### 2.1 System Architecture & Folder Structure

```mermaid
flowchart LR
    UI["React + Vite + TS"] <-->|"REST JSON + X-API-Key"| API["FastAPI (app/api)"]
    API -->|Stream bytes| Disk[("Local Volume /data/uploads")]
    API -->|SQLAlchemy 2| PG[("PostgreSQL 16 + pgvector")]
    API -->|Enqueue job| Redis[("Redis + RQ")]
    Redis -->|Dequeue| Worker["RQ Worker (app/worker)"]
    Worker -->|Read chunks/pages| Disk
    Worker -->|Parse & Split| Parse["pdfplumber / pypdfium2+OpenCV+Tesseract / pandas"]
    Worker -->|"Fixed delay + backoff (text, or vision on low OCR)"| Gemini["Google GenAI API (extraction + embeddings)"]
    Worker -->|Upsert units, records, issues, cross-checks, vectors| PG
```

```text
invoiceproof/
├── .env.example                    # All required env vars (API_KEY, GEMINI_*, limits) with safe defaults
├── .gitignore                      # Ignores .env, docs/task.md, docs/PROGRESS.md, uploads, venv, dist
├── AGENTS.md                       # Project engineering & working rules
├── README.md                       # Setup, architecture, prompts & AI disclosure, evaluation link
├── pyproject.toml                  # Python 3.12 dependencies & pytest/ruff config
├── alembic.ini
├── Dockerfile                      # python:3.12-slim + tesseract-ocr + OpenCV headless runtime libs
├── docker-compose.yml              # db (pgvector:pg16), redis (redis:7-alpine), api, worker, frontend
├── alembic/
│   ├── env.py
│   └── versions/
│       └── 0001_initial_schema.py
├── app/
│   ├── __init__.py
│   ├── config.py                   # pydantic-settings: env-driven API_KEY, model names, caps, delays
│   ├── db.py                       # SQLAlchemy 2 Engine & Session factory
│   ├── models.py                   # SQLAlchemy 2 typed ORM models
│   ├── schemas.py                  # Pydantic v2 DTOs (Decimal serialized as string)
│   ├── main.py                     # FastAPI app, CORS, router mount, lifespan checks
│   ├── prompts/
│   │   └── extraction.md           # Existing untrusted-data single-invoice extraction prompt
│   ├── api/
│   │   ├── deps.py                 # require_api_key (X-API-Key), DB Session, RQ queue, GenAIClient DI
│   │   ├── files.py                # Upload, list, status, authenticated download, failed-job reprocess
│   │   ├── records.py              # List, detail, manual PATCH correction, cross-check inspection
│   │   └── search.py               # Keyword + pgvector semantic hybrid search
│   ├── worker/
│   │   ├── queue.py                # RQ Queue helper & Retry configuration
│   │   └── tasks.py                # Idempotent pipeline orchestrator + per-job vision fallback budget
│   ├── parsing/
│   │   ├── sniff.py                # Size check, extension + magic-byte validation, streaming SHA-256
│   │   ├── pdf.py                  # 25-page windowed pdfplumber + single-page pypdfium2 OCR & page renderer
│   │   ├── ocr.py                  # OpenCV grayscale/deskew/denoise/threshold + pytesseract confidence
│   │   ├── spreadsheet.py          # XLSX/XLS/CSV reader (ledger-row mode + template-sheet mode)
│   │   └── splitter.py             # Deterministic multi-invoice page & row splitter
│   ├── extraction/
│   │   ├── client.py               # GenAIClient Protocol, GoogleGenAIClient (fixed delay + backoff), FakeGenAIClient
│   │   └── extractor.py            # 1-call-per-invoice text/vision extractor, Decimal coercion, ledger mapper
│   ├── validation/
│   │   ├── rules.py                # Document-type required fields, low-OCR warnings & Decimal math validation
│   │   ├── duplicates.py           # Duplicate invoice detection
│   │   └── crosscheck.py           # 3-tier PDF-to-PDF and PDF-to-Excel matching & diffing
│   └── search/
│       ├── embeddings.py           # Record text canonicalizer & batched 768-d embedding builder
│       └── query.py                # Hybrid FTS/trigram + pgvector cosine search query
├── frontend/
│   ├── Dockerfile
│   ├── nginx.conf                  # Serves built SPA & proxies /api to api:8000
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   ├── index.html
│   └── src/
│       ├── main.tsx
│       ├── App.tsx                 # Includes top-bar X-API-Key input (stored in sessionStorage)
│       ├── api.ts                  # Attaches X-API-Key header to all requests & blob downloads
│       ├── types.ts
│       └── components/
│           ├── UploadPanel.tsx
│           ├── SearchFilters.tsx
│           ├── RecordsTable.tsx
│           └── RecordDrawer.tsx
├── scripts/
│   ├── generate_fixtures.py        # Builds deterministic labeled PDFs, degraded scans, spreadsheets, 1000p PDF
│   └── evaluate.py                 # Runs labeled benchmark & writes measured metrics to docs/evaluation.md
├── docs/
│   ├── plan.md                     # This document
│   ├── evaluation.md               # Generated evaluation metrics report
│   ├── task.md                     # (gitignored)
│   └── PROGRESS.md                 # (gitignored)
└── tests/
    ├── conftest.py
    ├── test_parsing.py
    ├── test_splitter.py
    ├── test_extraction.py
    ├── test_validation.py
    ├── test_crosscheck.py
    └── test_api.py
```

### 2.2 Database Schema with Indexes (PostgreSQL 16 + `pgvector` + `pg_trgm`)

A single uploaded file (`source_files`) can contain 1..N pages/sheets (`file_units`) and yield 0..M logical invoices or receipts (`records`). All money columns use `NUMERIC(18, 4)` (`Decimal` in Python); floats are never used for financial values.

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 1. Physical uploaded files
CREATE TABLE source_files (
    id                UUID PRIMARY KEY,
    original_filename TEXT NOT NULL,
    stored_path       TEXT NOT NULL,
    mime_type         TEXT NOT NULL,
    file_ext          VARCHAR(16) NOT NULL,          -- pdf, jpg, png, tiff, xlsx, xls, csv
    source_kind       VARCHAR(16) NOT NULL,          -- pdf | image | spreadsheet
    sha256            CHAR(64) NOT NULL,
    size_bytes        BIGINT NOT NULL,
    status            VARCHAR(24) NOT NULL,          -- queued | parsing | extracting | validating | completed | partial_failed | failed
    total_units       INTEGER NULL,                  -- pages (PDF/TIFF/image) or logical units (spreadsheet)
    processed_units   INTEGER NOT NULL DEFAULT 0,
    error_code        VARCHAR(64) NULL,
    error_message     TEXT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX ix_source_files_sha256 ON source_files (sha256);
CREATE INDEX ix_source_files_status_created ON source_files (status, created_at DESC);

-- 2. Background job attempts & processing history
CREATE TABLE processing_jobs (
    id             UUID PRIMARY KEY,
    source_file_id UUID NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
    rq_job_id      VARCHAR(64) NULL,
    attempt        INTEGER NOT NULL DEFAULT 1,
    trigger        VARCHAR(24) NOT NULL,             -- upload | auto_retry | manual_reprocess
    state          VARCHAR(24) NOT NULL,             -- queued | running | succeeded | failed | canceled
    stage          VARCHAR(24) NULL,                 -- sniff | parse | split | extract | validate | embed
    metrics_json   JSONB NOT NULL DEFAULT '{}'::jsonb, -- tracks digital_pages, ocr_pages, vision_pages, llm_calls, durations_ms
    error_message  TEXT NULL,
    started_at     TIMESTAMPTZ NULL,
    finished_at    TIMESTAMPTZ NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX ix_processing_jobs_file_created ON processing_jobs (source_file_id, created_at DESC);
CREATE INDEX ix_processing_jobs_state ON processing_jobs (state);

-- 3. Per-page / per-sheet checkpointed raw text (keeps worker RAM bounded per window)
CREATE TABLE file_units (
    id                BIGSERIAL PRIMARY KEY,
    source_file_id    UUID NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
    unit_index        INTEGER NOT NULL,              -- 1-based page/frame/sheet index
    unit_label        VARCHAR(128) NOT NULL,         -- e.g. "page:1" or "sheet:Register"
    extraction_method VARCHAR(24) NOT NULL,          -- pdfplumber | ocr_tesseract | spreadsheet
    ocr_confidence    NUMERIC(5, 2) NULL,            -- 0.00..100.00 mean Tesseract confidence when OCR runs
    raw_text          TEXT NOT NULL,
    meta_json         JSONB NOT NULL DEFAULT '{}'::jsonb, -- includes needs_vision flag, deskew_deg, warnings
    CONSTRAINT uq_file_units_file_index UNIQUE (source_file_id, unit_index)
);

-- 4. Logical extracted invoices and receipts (1..M per source_file)
CREATE TABLE records (
    id                    UUID PRIMARY KEY,
    source_file_id        UUID NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
    segment_index         INTEGER NOT NULL,          -- 0-based deterministic index inside source_file
    source_kind           VARCHAR(16) NOT NULL,      -- pdf | image | spreadsheet
    page_start            INTEGER NULL,
    page_end              INTEGER NULL,
    sheet_name            VARCHAR(128) NULL,
    row_number            INTEGER NULL,
    document_type         VARCHAR(16) NOT NULL DEFAULT 'invoice',  -- invoice | receipt
    extraction_mode       VARCHAR(24) NOT NULL DEFAULT 'gemini_text', -- gemini_text | gemini_vision | spreadsheet_map
    extraction_status     VARCHAR(24) NOT NULL DEFAULT 'extracted',-- extracted | failed
    validation_status     VARCHAR(24) NOT NULL DEFAULT 'valid',    -- valid | needs_review
    needs_review          BOOLEAN NOT NULL DEFAULT FALSE,
    invoice_number        TEXT NULL,
    norm_invoice_number   TEXT NULL,                 -- uppercase stripped alphanumeric key
    invoice_date          DATE NULL,
    invoice_date_raw      TEXT NULL,
    supplier_name         TEXT NULL,
    norm_supplier_name    TEXT NULL,                 -- lowercase punctuation/corp-suffix stripped key
    customer_name         TEXT NULL,
    currency              CHAR(3) NULL,
    subtotal              NUMERIC(18, 4) NULL,
    tax                   NUMERIC(18, 4) NULL,
    discount              NUMERIC(18, 4) NULL,
    shipping              NUMERIC(18, 4) NULL,
    total                 NUMERIC(18, 4) NULL,
    uncertain_fields      JSONB NOT NULL DEFAULT '[]'::jsonb,
    evidence_json         JSONB NOT NULL DEFAULT '{}'::jsonb,
    raw_text              TEXT NOT NULL,
    search_tsv            TSVECTOR GENERATED ALWAYS AS (
                              setweight(to_tsvector('simple', coalesce(invoice_number, '')), 'A') ||
                              setweight(to_tsvector('simple', coalesce(supplier_name, '')), 'A') ||
                              setweight(to_tsvector('simple', coalesce(customer_name, '')), 'B') ||
                              setweight(to_tsvector('english', coalesce(raw_text, '')), 'C')
                          ) STORED,
    embedding             vector(768) NULL,
    is_manually_corrected BOOLEAN NOT NULL DEFAULT FALSE,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_records_file_segment UNIQUE (source_file_id, segment_index)
);

CREATE INDEX ix_records_norm_inv_num ON records (norm_invoice_number) WHERE norm_invoice_number IS NOT NULL;
CREATE INDEX ix_records_supplier_date_total ON records (norm_supplier_name, invoice_date, total);
CREATE INDEX ix_records_filters ON records (needs_review, document_type, source_kind, invoice_date DESC);
CREATE INDEX ix_records_total ON records (total);
CREATE INDEX ix_records_search_tsv ON records USING GIN (search_tsv);
CREATE INDEX ix_records_supplier_trgm ON records USING GIN (supplier_name gin_trgm_ops);
-- HNSW index (unlike IVFFlat, remains accurate when created on an empty table and populated incrementally)
CREATE INDEX ix_records_embedding_hnsw ON records USING hnsw (embedding vector_cosine_ops);

-- 5. Line items per record
CREATE TABLE record_line_items (
    id          BIGSERIAL PRIMARY KEY,
    record_id   UUID NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    line_index  INTEGER NOT NULL,
    description TEXT NULL,
    quantity    NUMERIC(18, 4) NULL,
    unit_price  NUMERIC(18, 4) NULL,
    amount      NUMERIC(18, 4) NULL,
    CONSTRAINT uq_line_items_record_idx UNIQUE (record_id, line_index)
);

-- 6. Validation, duplicate & cross-check flags per record
CREATE TABLE validation_issues (
    id                BIGSERIAL PRIMARY KEY,
    record_id         UUID NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    code              VARCHAR(64) NOT NULL,
    severity          VARCHAR(16) NOT NULL,          -- error | warning
    field_name        VARCHAR(64) NULL,
    message           TEXT NOT NULL,
    expected_value    TEXT NULL,
    actual_value      TEXT NULL,
    related_record_id UUID NULL REFERENCES records(id) ON DELETE SET NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX ix_validation_issues_record ON validation_issues (record_id);
CREATE INDEX ix_validation_issues_code ON validation_issues (code);

-- 7. Pairwise PDF-to-PDF and PDF-to-Excel cross-check matches
CREATE TABLE cross_checks (
    id               UUID PRIMARY KEY,
    source_record_id UUID NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    target_record_id UUID NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    check_kind       VARCHAR(24) NOT NULL,           -- pdf_to_pdf | pdf_to_excel
    match_tier       VARCHAR(32) NOT NULL,           -- exact_inv_supplier | exact_inv_only | fuzzy_supplier_date_total
    match_confidence NUMERIC(4, 3) NOT NULL,
    outcome          VARCHAR(24) NOT NULL,           -- matched | discrepancy | duplicate
    diff_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_cross_checks_pair UNIQUE (source_record_id, target_record_id)
);

CREATE INDEX ix_cross_checks_target ON cross_checks (target_record_id);
CREATE INDEX ix_cross_checks_kind_outcome ON cross_checks (check_kind, outcome);

-- 8. Audit trail of manual user edits
CREATE TABLE record_revisions (
    id                  BIGSERIAL PRIMARY KEY,
    record_id           UUID NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    changed_fields_json JSONB NOT NULL,
    note                TEXT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX ix_record_revisions_record ON record_revisions (record_id, created_at DESC);
```

### 2.3 REST API Contract with Examples

- **Base path**: `/api/v1`
- **Authentication**: **Every endpoint except `GET /api/v1/health` requires header `X-API-Key: <API_KEY>`**, verified in `app/api/deps.py` using constant-time `secrets.compare_digest` against `settings.api_key` (loaded from `.env`). Missing or invalid keys return `401 Unauthorized`:
```json
{
  "error": {
    "code": "UNAUTHORIZED",
    "message": "Missing or invalid X-API-Key header."
  }
}
```
- **Number encoding**: Money and quantities are always serialized as **exact decimal strings** (e.g., `"1250.50"`, never JSON floats) or `null`.
- **Error envelope**:
```json
{
  "error": {
    "code": "UNSUPPORTED_FILE_TYPE",
    "message": "File 'payload.exe' magic bytes do not match allowed formats (pdf, jpg, png, tiff, xlsx, xls, csv)."
  }
}
```

#### 1. `POST /api/v1/files` — Multi-File Upload (`202 Accepted`, requires `X-API-Key`)
- **Request**: `multipart/form-data` with `files` (1..50 files) and optional query param `force=false` (set `true` to bypass SHA-256 deduplication).
- **Response (`202 Accepted`)**:
```json
{
  "files": [
    {
      "id": "8f1d4b92-3b6a-4c1f-9f0a-21c9d0e4a111",
      "original_filename": "march_batch_invoices.pdf",
      "source_kind": "pdf",
      "status": "queued",
      "job_id": "4c92a710-1a2e-4f88-8b2c-91a3f2d7e222",
      "deduplicated": false
    },
    {
      "id": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
      "original_filename": "ap_register_march.xlsx",
      "source_kind": "spreadsheet",
      "status": "queued",
      "job_id": "7e6d5c4b-3a2f-4e1d-9c8b-7a6f5e4d3c2b",
      "deduplicated": false
    }
  ]
}
```

#### 2. `GET /api/v1/files` & `GET /api/v1/files/{file_id}` — Processing Status & History (requires `X-API-Key`)
- **Query params (`GET /api/v1/files`)**: `status`, `limit=25`, `offset=0`.
- **Response (`GET /api/v1/files/{file_id}`, `200 OK`)**:
```json
{
  "id": "8f1d4b92-3b6a-4c1f-9f0a-21c9d0e4a111",
  "original_filename": "march_batch_invoices.pdf",
  "source_kind": "pdf",
  "file_ext": "pdf",
  "size_bytes": 18452010,
  "status": "extracting",
  "total_units": 1000,
  "processed_units": 425,
  "record_count": 210,
  "needs_review_count": 14,
  "error_code": null,
  "error_message": null,
  "jobs": [
    {
      "id": "4c92a710-1a2e-4f88-8b2c-91a3f2d7e222",
      "attempt": 1,
      "trigger": "upload",
      "state": "running",
      "stage": "extract",
      "metrics": {
        "digital_pages": 936,
        "ocr_pages": 64,
        "vision_pages": 6,
        "llm_calls": 210
      },
      "started_at": "2026-12-28T07:40:02Z",
      "finished_at": null
    }
  ],
  "created_at": "2026-12-28T07:40:00Z"
}
```
- **`GET /api/v1/files/{file_id}/download`** (requires `X-API-Key`; frontend fetches via `Blob` + `URL.createObjectURL` so the key is never leaked in URL query strings): Streams raw uploaded file with headers `Content-Disposition: attachment; filename="..."` and `X-Content-Type-Options: nosniff`.

#### 3. `POST /api/v1/files/{file_id}/reprocess` — Failed-Job Reprocessing (`202 Accepted`, requires `X-API-Key`)
- **Request**:
```json
{
  "mode": "failed_only",
  "overwrite_manual": false
}
```
- **Response (`202 Accepted`)**:
```json
{
  "file_id": "8f1d4b92-3b6a-4c1f-9f0a-21c9d0e4a111",
  "job_id": "c3d4e5f6-1122-4334-9556-778899aabbcc",
  "status": "queued"
}
```

#### 4. `GET /api/v1/records` & `GET /api/v1/records/{record_id}` — Extracted Results (requires `X-API-Key`)
- **Query params (`GET /api/v1/records`)**: `file_id`, `document_type` (`invoice`|`receipt`), `source_kind`, `needs_review` (`true`|`false`), `issue_code`, `crosscheck_outcome` (`matched`|`discrepancy`|`duplicate`|`unmatched`), `supplier`, `currency`, `date_from`, `date_to`, `min_total`, `max_total`, `limit=25`, `offset=0`.
- **Response (`GET /api/v1/records/{record_id}`, `200 OK`)**:
```json
{
  "id": "b1029384-7564-4c3b-9a21-f0e1d2c3b4a5",
  "source_file_id": "8f1d4b92-3b6a-4c1f-9f0a-21c9d0e4a111",
  "original_filename": "march_batch_invoices.pdf",
  "segment_index": 0,
  "source_kind": "pdf",
  "page_start": 1,
  "page_end": 2,
  "sheet_name": null,
  "row_number": null,
  "document_type": "invoice",
  "extraction_mode": "gemini_vision",
  "extraction_status": "extracted",
  "validation_status": "needs_review",
  "needs_review": true,
  "is_manually_corrected": false,
  "invoice_number": "INV-2026-0042",
  "invoice_date": "2026-03-14",
  "invoice_date_raw": "14 Mar 2026",
  "supplier_name": "Acme Industrial Supplies Ltd.",
  "customer_name": "Northwind Logistics",
  "currency": "USD",
  "subtotal": "1000.00",
  "tax": "100.00",
  "discount": null,
  "shipping": "25.00",
  "total": "1150.00",
  "line_items": [
    {
      "line_index": 0,
      "description": "Hydraulic Valve Kit",
      "quantity": "10.00",
      "unit_price": "100.00",
      "amount": "1000.00"
    }
  ],
  "uncertain_fields": ["tax"],
  "evidence": {
    "invoice_number": "Invoice No: INV-2026-0042",
    "total": "TOTAL DUE: $1,150.00"
  },
  "validation_issues": [
    {
      "code": "TOTAL_MATH_MISMATCH",
      "severity": "error",
      "field_name": "total",
      "message": "subtotal (1000.00) + tax (100.00) + shipping (25.00) = 1125.00, which differs from total (1150.00).",
      "expected_value": "1125.00",
      "actual_value": "1150.00",
      "related_record_id": null
    },
    {
      "code": "CROSSCHECK_MISMATCH",
      "severity": "error",
      "field_name": "total",
      "message": "Discrepancy against spreadsheet 'ap_register_march.xlsx' (Sheet 'Invoices', Row 18): total is 1150.00 in PDF vs 1125.00 in spreadsheet.",
      "expected_value": "1125.00",
      "actual_value": "1150.00",
      "related_record_id": "d9e8f7a6-5b4c-4d3e-8f2a-1b0c9d8e7f6a"
    }
  ],
  "cross_checks": [
    {
      "id": "55aa66bb-77cc-48dd-99ee-001122334455",
      "check_kind": "pdf_to_excel",
      "match_tier": "exact_inv_supplier",
      "match_confidence": "1.000",
      "outcome": "discrepancy",
      "counterpart_record_id": "d9e8f7a6-5b4c-4d3e-8f2a-1b0c9d8e7f6a",
      "counterpart_label": "ap_register_march.xlsx (Invoices #18)",
      "diff": {
        "total": { "source": "1150.00", "target": "1125.00", "delta": "25.00" }
      }
    }
  ],
  "raw_text": "ACME INDUSTRIAL SUPPLIES LTD...\nInvoice No: INV-2026-0042...",
  "revisions": []
}
```

#### 5. `PATCH /api/v1/records/{record_id}` — Manual Correction & Re-Validation (`200 OK`, requires `X-API-Key`)
Updates specified fields, records an audit diff in `record_revisions`, sets `is_manually_corrected = true`, clears edited fields from `uncertain_fields`, synchronously re-runs `Decimal` validation + duplicate/cross-check matching, and refreshes the record's embedding.
- **Request**:
```json
{
  "tax": "125.00",
  "total": "1150.00",
  "note": "Verified smudged tax digit on page 2 scan ($125.00, not $100.00)."
}
```
- **Response (`200 OK`)**: Updated record representation (where `TOTAL_MATH_MISMATCH` is now resolved, while `CROSSCHECK_MISMATCH` against Excel row 18 remains visible until the ledger or invoice is reconciled).

#### 6. `GET /api/v1/search` — Hybrid Keyword + Semantic Search (`200 OK`, requires `X-API-Key`)
- **Query params**: `q` (search query text), `mode` (`hybrid` [default] | `keyword` | `semantic`), plus optional structured filters `document_type`, `source_kind`, `needs_review`, `supplier`, `currency`, `date_from`, `date_to`, `min_total`, `max_total`, `limit=20`, `offset=0`.
- **Ranking**:
  - `keyword`: PostgreSQL `ts_rank_cd(search_tsv, websearch_to_tsquery(...))` + `ILIKE` / trigram boost on `invoice_number` and `supplier_name`.
  - `semantic`: Embeds `q` via `gemini-embedding-001` (`output_dimensionality=768`) and orders by `1 - (embedding <=> :q_vec)` over records passing SQL filters.
  - `hybrid`: Reciprocal Rank Fusion (`score = 1/(60 + rank_kw) + 1/(60 + rank_sem)`) combining top-50 keyword and top-50 vector hits; gracefully falls back to `keyword` if Gemini embedding API is unreachable.
- **Response (`200 OK`)**:
```json
{
  "query": "hydraulic valve repairs march",
  "mode": "hybrid",
  "total": 1,
  "items": [
    {
      "record_id": "b1029384-7564-4c3b-9a21-f0e1d2c3b4a5",
      "score": 0.0328,
      "document_type": "invoice",
      "invoice_number": "INV-2026-0042",
      "invoice_date": "2026-03-14",
      "supplier_name": "Acme Industrial Supplies Ltd.",
      "total": "1150.00",
      "currency": "USD",
      "needs_review": true,
      "snippet": "...10.00 x Hydraulic Valve Kit @ 100.00 = 1000.00..."
    }
  ]
}
```

#### 7. `GET /api/v1/health` — Unauthenticated Readiness Check (`200 OK`, **no `X-API-Key` required**)
Returns DB (`pgvector` ready), Redis connection status, and active RQ worker count for container orchestration probes.

---

## 3. Job States, Retries, Idempotency, and 1,000-Page Memory & Rate-Limit Bounds

> **Note on numbers below**: All memory footprints, API request counts, and processing durations in this section are **engineering estimates** prior to implementation. Actual peak RSS, API call counts, and latencies will be measured via `scripts/evaluate.py` and reported in `docs/evaluation.md`.

### 3.1 File & Job State Machine

```mermaid
stateDiagram-v2
    [*] --> queued: POST /api/v1/files
    queued --> parsing: Worker dequeues job
    parsing --> failed: Corrupt / encrypted / empty file (no retry)
    parsing --> extracting: All file_units checkpointed & split
    extracting --> validating: Segments extracted (or retries exhausted)
    validating --> completed: All segments extracted & validated
    validating --> partial_failed: >=1 segment extracted, >=1 segment failed LLM
    extracting --> failed: 0 segments extractable
    failed --> queued: POST /files/{id}/reprocess
    partial_failed --> queued: POST /files/{id}/reprocess
```

- **Why `partial_failed` matters**: If 1 segment out of ~500 in a 1,000-page PDF fails extraction after retries, throwing away 499 valid invoices is unacceptable. `partial_failed` commits all valid records, writes a placeholder `records` row for the failed segment (`extraction_status = 'failed'`, `needs_review = true`, `EXTRACTION_FAILED` issue), and lets the user reprocess *only* failed segments via `POST /api/v1/files/{id}/reprocess`.

### 3.2 Two-Tier Retry Strategy

1. **Inner API-call retry (`app/extraction/client.py`)**:
   - Retries **only transient errors**: Gemini HTTP `429`, `500`, `502`, `503`, `504`, and socket timeouts.
   - Exponential backoff with jitter (`GEMINI_MAX_RETRIES=4` default): `sleep = max(retry_after_header, random(0.5, 1.0) * min(60, 2 ** attempt))`.
   - Deterministic input failures (`PDFSyntaxError`, `PdfiumError`, invalid image header, encrypted workbook, empty file) **never retry**; they fail immediately with typed `error_code` (`CORRUPT_FILE`, `ENCRYPTED_FILE`, `EMPTY_FILE`).
2. **Outer RQ worker retry (`app/worker/queue.py`)**:
   - Enqueued with `job_timeout=3600` and `Retry(max=2, interval=[15, 60])` (worker started via `rq worker --with-scheduler`).
   - Recovers automatically if the worker container restarts or loses its DB/Redis socket mid-file.

### 3.3 Strict Idempotency Across Every Stage

| Layer | Mechanism | Guarantee |
|---|---|---|
| **File upload** | Streaming `SHA-256` hash indexed on `source_files(sha256)` | Re-uploading the exact same 1,000-page PDF returns existing completed file (`deduplicated: true`) unless `force=true`. |
| **Page / sheet parsing** | `UNIQUE (source_file_id, unit_index)` on `file_units` | Worker queries already-persisted `unit_index` set and skips parsed pages on retry; inserts use `ON CONFLICT DO NOTHING`. |
| **Segment extraction** | Deterministic splitter + `UNIQUE (source_file_id, segment_index)` on `records` | Retry or `mode="failed_only"` skips segments where `extraction_status = 'extracted'`. `mode="full"` skips `is_manually_corrected = true` unless `overwrite_manual = true`. |
| **Line items, issues & cross-checks** | Transactional delete-and-replace scoped to `record_id` | Re-running validation/cross-check N times yields identical `record_line_items`, `validation_issues`, and `cross_checks` rows with zero duplicates. |

### 3.4 Keeping 1,000 Pages Within Bounded Memory (Estimated < 350 MB Worker RSS, To Be Measured)

Rendering 1,000 A4 pages at 200 DPI RGB in memory simultaneously would allocate an estimated `~11.6 GB`, and keeping `pdfplumber` page caches open across 1,000 pages can accumulate an estimated `~1–3 GB` of `pdfminer.six` layout objects. We enforce **O(window) memory (estimated < 350 MB peak RSS, to be verified in `scripts/evaluate.py`)** via five rules:

1. **Chunked upload to disk**: `POST /api/v1/files` reads `UploadFile` in `1 MB` chunks, feeding `hashlib.sha256()` and writing directly to `UPLOAD_DIR/{uuid}.{ext}`, aborting immediately if bytes exceed `MAX_UPLOAD_MB` (`100 MB`). Estimated API buffer overhead per upload: `~1 MB`.
2. **25-page `pdfplumber` windows with explicit cache flushing**:
   - Check page count via `with pdfium.PdfDocument(path) as doc: total_pages = len(doc)` (estimated `< 15 MB` pointer table), enforcing `MAX_PAGES_PER_FILE` (`1200`).
   - Loop over `[start .. start + 24]` windows (`PDF_PARSE_WINDOW_PAGES=25`): open `with pdfplumber.open(path) as pdf:`, extract digital text for each page in the slice, call `page.flush_cache()` immediately after each page, exit the `with` block every 25 pages, and run `gc.collect()` so `pdfminer.six` drops its internal object cache.
3. **Single-page lazy grayscale OCR with C-buffer teardown**:
   - Local OCR runs only on image files and on PDF pages where digital text has `< 40` non-whitespace chars (`OCR_MIN_DIGITAL_CHARS`) or `> 20%` garbled replacement/CID tokens.
   - Open that single page in `pypdfium2`, render at `scale = 200 / 72.0` with `grayscale=True` (estimated `~3.8 MB` raw bitmap for A4), run OpenCV preprocessing (upscale small images, denoise, deskew, adaptive/Otsu threshold) + `pytesseract.image_to_data` (capturing `ocr_confidence`), and immediately free foreign C memory inside `try/finally`: `bitmap.close()` and `page.close()`.
4. **Capped Gemini Vision Fallback on Low-OCR-Confidence Pages/Images**:
   - If a scanned page or uploaded image yields `ocr_confidence < OCR_VISION_FALLBACK_THRESHOLD` (default `65.0`) or sparse OCR output (`< 25` chars on a non-blank image/page), `file_units.meta_json["needs_vision"] = true` is recorded (no image bytes are held in RAM across pages).
   - During extraction of that invoice segment, if `job_vision_pages_used < VISION_MAX_PAGES_PER_JOB` (default `25` pages/job), the worker lazily renders/reads at most `VISION_MAX_PAGES_PER_INVOICE` (default `3`) flagged pages as PNG bytes, passes them via `types.Part.from_bytes(data=png_bytes, mime_type="image/png")` alongside the prompt in **that invoice's single `generate_content` call**, increments `job_vision_pages_used`, and discards the PNG buffers immediately in `finally:`.
   - If `job_vision_pages_used` hits `VISION_MAX_PAGES_PER_JOB`, remaining low-confidence segments extract from Tesseract text only and receive a `LOW_OCR_CONFIDENCE` validation warning (`needs_review = true`).
5. **DB checkpoint flush per window**:
   - At the end of every 25-page window, bulk-insert `file_units`, update `source_files.processed_units`, commit, and discard Python strings. Spreadsheets stream CSVs via `pd.read_csv(..., chunksize=500, dtype=str)` and `.xlsx` via `openpyxl.load_workbook(..., read_only=True, data_only=True)`.

### 3.5 Staying Within Gemini API Rate Limits (1 Call per Invoice + Simple Delay & Backoff)

1. **One Extraction Call per Invoice**:
   - Every PDF, image, or visual-template-sheet invoice makes **exactly 1 `generate_content` call** using `app/prompts/extraction.md` (with optional `Part.from_bytes` image attachments when vision fallback triggers — still 1 call, not 2).
   - Tabular Excel/CSV ledger rows use deterministic column mapping (**0 extraction calls per row**).
   - Vector embeddings use `client.models.embed_content` with `contents` batched up to `EMBEDDING_BATCH_SIZE=50` records per call (`output_dimensionality=768`).
   - Multi-invoice prompt batching is intentionally excluded from the initial build and reserved strictly as a later fallback if measured rate limits ever require it.
2. **Simple Rate Limiter (`app/extraction/client.py`)**:
   - **Fixed minimum request delay**: Monotonic-clock pacer enforces at least `GEMINI_REQUEST_DELAY_SECONDS` (configurable in `.env`, e.g., `0.5`–`1.0`s on paid Tier 1, `4.5`s on a 15-RPM free tier) between consecutive Gemini API calls in the worker.
   - **Retry with exponential backoff + jitter**: Any HTTP `429` or transient `5xx`/timeout retries up to `GEMINI_MAX_RETRIES=4` times (`sleep = max(retry_after, random(0.5, 1.0) * min(60, 2 ** attempt))`).
3. **Estimated API Call Volume (To Be Measured)**:
   - A 1,000-page PDF containing an *estimated* 500 two-page invoices requires an **estimated ~500 extraction calls + ~10 batched embedding calls (~510 Gemini calls total)**; a 1,000-page PDF of 1-page invoices requires an **estimated ~1,000 extraction calls + ~20 embedding calls (~1,020 calls total)**.
   - A 1,000-row Excel register requires **0 extraction calls + an estimated ~20 embedding calls**.
   - At an estimated `GEMINI_REQUEST_DELAY_SECONDS=0.5` on paid Tier 1 (`gemini-2.5-flash`), ~510 calls pace across **an estimated ~4.5–8 minutes** without triggering `429` storms, while checkpointing every completed invoice to Postgres as it goes.

---

## 4. Splitting One File Holding Many Invoices

Boundary detection runs **deterministically in Python (`app/parsing/splitter.py`)** over persisted `file_units`—never by sending a huge multi-invoice blob to the LLM.

### 4.1 Multi-Page PDFs and Multi-Frame TIFFs

Multi-frame TIFFs extract 1 `file_unit` per frame and pass through the exact same page-splitter as PDFs:

1. **Drop blank/separator pages**: Digital pages with `< 15` non-whitespace characters (and scanned pages verified near-empty by pixel variance + OCR) close any open segment and are skipped; non-blank pages whose OCR failed (`needs_vision = true`) are **kept** so vision fallback can read them.
2. **Extract lightweight page signals** (regex scan over top 35% header lines and bottom 30% footer lines of each non-blank page `p`):
   - `page_num_tuple`: matches `Page\s*(\d+)\s*(?:of|/)\s*(\d+)` -> `(current, total)`.
   - `doc_id`: matches labeled ID `(?:Invoice|Inv|Receipt|Credit\s*Note|Bill)\s*(?:No\.?|Number|#|ID)\s*[:#-]?\s*([A-Z0-9][A-Z0-9/-]{2,})`.
   - `has_doc_title_top`: top 12 lines contain standalone `TAX INVOICE`, `INVOICE`, `RECEIPT`, `SALES RECEIPT`, or `BILL TO`.
   - `has_terminal_total_bottom`: bottom 12 lines contain `TOTAL DUE`, `AMOUNT DUE`, `GRAND TOTAL`, `BALANCE DUE`, `TOTAL PAID`, or `CHANGE DUE` followed by a currency/decimal number.
   - `is_table_continuation_top`: top 8 lines start with line-item column headers or `CONTINUED` / `BROUGHT FORWARD` without a new `BILL TO` block.
3. **Evaluate boundary decision between page `p-1` and page `p`** (in strict priority order):
   - **Rule A — Explicit Page Counter**:
     - If `p` has `page_num_tuple == (1, K)`: **SPLIT** before `p`.
     - If `p` has `page_num_tuple == (m, K)` with `m > 1`: **ATTACH** `p` to `p-1`.
   - **Rule B — Explicit Document ID Comparison**:
     - If both `p-1` and `p` carry a labeled `doc_id`:
       - `norm(doc_id[p]) != norm(doc_id[p-1])` -> **SPLIT** before `p`.
       - `norm(doc_id[p]) == norm(doc_id[p-1])` -> **ATTACH** `p` to `p-1` (critical: multi-page ERP invoices often repeat the same `Invoice #` in every page header).
   - **Rule C — Weighted Structural Score (for unnumbered pages & concatenated receipts)**:
     - Compute `score = 0`:
       - `+3` if `p-1.has_terminal_total_bottom` and `p.has_doc_title_top`
       - `+2` if `p-1.has_terminal_total_bottom` and `p` introduces a `doc_id` that was absent or different
       - `+2` if `p-1` ended with payment/receipt footer (`THANK YOU`, `AUTH CODE`, `VISA`, `MASTERCARD`) and `p` opens with a new merchant header line
       - `-3` if `p.is_table_continuation_top`
     - `score >= 3` -> **SPLIT** before `p`; otherwise **ATTACH** `p` to `p-1`.
   - **Rule D — Oversize Guard (`MAX_PAGES_PER_INVOICE=15`)**:
     - Force a split if a segment reaches 15 pages, tagging the resulting record with `SEGMENT_OVERSIZED` (`needs_review = true`) so an unsplit appendix cannot overflow context limits.

### 4.2 Spreadsheets (`XLSX`, `XLS`, `CSV`)

Each non-empty worksheet (or CSV file) is classified into one of two modes:

1. **Mode A — Tabular Ledger / Invoice Register** (header row in first 15 rows matches `>= 3` canonical field aliases such as `invoice_no`/`inv_#`, `date`, `vendor`/`supplier`, `customer`, `subtotal`, `vat`/`tax`, `total`/`amount`):
   - **Summary ledger** (no line-item columns): Each non-empty data row (excluding summary/footer `TOTAL` rows) becomes **1 `record`** (`sheet_name`, `row_number`).
   - **Line-item denormalized export** (line-item columns present and consecutive/shared rows share the same `(norm_supplier_name, norm_invoice_number)`): Grouped into **1 `record`** with multiple `record_line_items`. Header totals repeated across grouped rows are taken once (and cross-checked against `sum(line_items.amount)` in `Decimal`).
2. **Mode B — Visual Single-Invoice Template Sheet** (`< 3` canonical ledger headers found):
   - Non-empty cells of that sheet are serialized into pipe-aligned text as 1 segment and passed through the standard single-invoice Gemini extractor. A workbook with 8 invoice tabs produces 8 segments (`segment_index = 0..7`).

---

## 5. PDF-to-PDF and PDF-to-Excel Cross-Checking

Cross-checking (`app/validation/crosscheck.py`) compares extracted records across files and formats using **indexed SQL candidate lookup + deterministic `Decimal` comparison** (never LLM guessing).

### 5.1 Canonical Key Normalization

- **`norm_invoice_number`**:
  - Uppercase, strip whitespace and separators (`-`, `/`, `.`, `#`, `_`): `"INV-2026/0042"` -> `"INV20260042"`.
  - Also compute `numeric_core` stripping leading zeroes on purely numeric strings (`"00042"` -> `"42"`) so Excel integer cells that dropped leading zeroes still match the PDF's `"00042"`.
- **`norm_supplier_name`**:
  - NFKC normalize, lowercase, `&` -> `and`, strip punctuation, remove standalone legal suffixes (`inc`, `llc`, `ltd`, `limited`, `corp`, `corporation`, `co`, `company`, `plc`, `gmbh`), collapse whitespace (`"Acme Industrial Supplies, Ltd."` -> `"acme industrial supplies"`).
- **`supplier_compatible(a, b)`**:
  - `True` if `norm_a == norm_b`, or one is a prefix/substring of the other (`len >= 4`), or `pg_trgm` / `SequenceMatcher` similarity `>= 0.82` (absorbs minor OCR typos like `"Acne"` vs `"Acme"`).

### 5.2 Candidate Pools & Pair Ordering

- **`pdf_to_excel`**: Matches `records` where `source_kind IN ('pdf', 'image')` against `records` where `source_kind = 'spreadsheet'`. Always stores the PDF/image record as `source_record_id` and the spreadsheet record as `target_record_id` so `(source, target)` is canonical regardless of whether the PDF or the Excel file was uploaded first.
- **`pdf_to_pdf`**: Matches `records` where `source_kind IN ('pdf', 'image')` against other `pdf`/`image` records (`id != self.id`), storing `(LEAST(id_a, id_b), GREATEST(id_a, id_b))` to prevent duplicate mirror rows.

### 5.3 Three-Tier Matching Cascade

For a record `R`, search its target pool in priority order (stopping at the highest-confidence matching tier per counterpart):

| Tier | Name & Confidence | Match Condition | Real-World Case Covered |
|---|---|---|---|
| **Tier 1** | `exact_inv_supplier` (`1.000`) | `norm_invoice_number` matches (exact or leading-zero numeric core) **AND** `supplier_compatible(R, C)` | Standard AP invoice vs Excel register row or duplicate/revised vendor PDF—even when amounts or dates disagree. |
| **Tier 2** | `exact_inv_only` (`0.850`) | `norm_invoice_number` matches (`len >= 4`) **AND** (one side has `supplier_name IS NULL`, **OR** `len >= 6` with non-conflicting suppliers, **OR** `abs(R.total - C.total) <= 0.02` / `invoice_date` within `±3 days`) | Single-vendor Excel sheets that omit a `Supplier` column, or heavily stylized PDF logos where supplier name was missed by OCR. Prevents false matches when two unrelated vendors both use generic `#1001`. |
| **Tier 3** | `fuzzy_supplier_date_total` (`0.750`) | Tier 1 & 2 found no match; `supplier_compatible(R, C)` **AND** `invoice_date` within `±1 day` **AND** `abs(R.total - C.total) <= 0.02` **AND** non-conflicting `currency` | Receipts without invoice numbers, or scanned PDFs where OCR misread a character in the invoice number (`INV-8B01` vs `INV-8801`). |

### 5.4 Field Comparison & Discrepancy Classification

Once `R` and `C` are paired, compare populated fields in `Decimal` (amount tolerance `MATH_TOLERANCE = 0.02`):
- `total` (always compared if non-null on either side)
- `subtotal`, `tax`, `discount`, `shipping` (compared **only** when non-null on **both** records, so summary Excel ledgers that only list `Total` do not cause false mismatches)
- `currency` (when non-null on both)
- `invoice_date` (exact date match when non-null on both)
- `norm_invoice_number` (when non-null on both; highlights OCR invoice-number typos caught by Tier 3)

**Outcome rules**:
1. **`pdf_to_excel`**:
   - No field diffs -> `outcome = 'matched'` (green badge in UI; confirms PDF reconciles with Excel).
   - `>= 1` field diff -> `outcome = 'discrepancy'`, populates `diff_json`, and creates `CROSSCHECK_MISMATCH` (`severity = 'error'`, `needs_review = true`).
2. **`pdf_to_pdf`**:
   - No field diffs -> `outcome = 'duplicate'`, creates `DUPLICATE_INVOICE` (`severity = 'error'`, `needs_review = true`).
   - `>= 1` field diff -> `outcome = 'discrepancy'`, populates `diff_json`, and creates `CROSSCHECK_MISMATCH` (`"Conflicting PDF versions for same invoice"`, `severity = 'error'`, `needs_review = true`).

---

## 6. Assumptions, Risks, Simplest Acceptable Scope, and 1-Day Schedule

### 6.1 Assumptions

1. **Authentication & untrusted data model**: Every API endpoint except `GET /api/v1/health` is protected by `X-API-Key` (`API_KEY` in `.env`); multi-user login and RBAC are out of scope. Every uploaded file and extracted text string is treated strictly as untrusted data (`AGENTS.md`).
2. **Document language & currency**: English / Latin-script documents for local Tesseract (`tesseract-ocr-eng`), with Gemini vision fallback covering severely degraded scans/photos up to `VISION_MAX_PAGES_PER_JOB`. Any ISO 4217 currency code is stored as printed; FX conversion is out of scope (currency mismatches across matched records trigger `CROSSCHECK_MISMATCH`).
3. **Receipts vs. Invoices**: Thermal/POS receipts often omit `invoice_number`, `customer_name`, `subtotal`, or `tax`. Per `AGENTS.md`, `document_type = 'receipt'` only requires `total` plus at least one of `(supplier_name, invoice_date)` to pass missing-field validation.
4. **Encrypted files**: Password-protected PDFs or encrypted Excel workbooks transition cleanly to `status = 'failed'`, `error_code = 'ENCRYPTED_FILE'`.
5. **1,000-page SLA (estimates until measured)**: Processed asynchronously in the RQ worker with live page-level progress (`processed_units / total_units`), estimated `< 350 MB` worker RSS, and simple `GEMINI_REQUEST_DELAY_SECONDS` + exponential backoff pacing; actual memory, API call counts, and wall-clock duration will be measured and published in `docs/evaluation.md`.

### 6.2 Top Risks & Concrete Mitigations

| Risk | Likelihood / Impact | Mitigation |
|---|---|---|
| **1-day schedule slip** leaves frontend, evaluation report, or walkthrough unfinished | **High / Fatal** | Lock schema & contracts first; keep extraction 1-call-per-invoice and rate limiting simple (fixed delay + backoff); use plain React + CSS components and scripted fixture generation. |
| **Poor-quality scans / smudged receipts unreadable by Tesseract** | **High / High** | OpenCV deskew/denoise/threshold preprocessing first, backed by **Gemini vision fallback** (`Part.from_bytes`) whenever `ocr_confidence < OCR_VISION_FALLBACK_THRESHOLD` or text is sparse, bounded by `VISION_MAX_PAGES_PER_JOB` so a bad 1,000-page scan cannot blow up cost. |
| **Worker OOM on 1,000-page PDF** | **Medium / High** | 25-page `pdfplumber` flush/reopen loop + single-page grayscale `pypdfium2` render with `finally: bitmap.close(); page.close()` + lazy per-invoice vision PNG creation + 1,000-page RSS measurement in `scripts/evaluate.py`. |
| **Gemini `429` quota / transient `503` failures** | **High / Medium** | Fixed per-request delay (`GEMINI_REQUEST_DELAY_SECONDS`) + exponential backoff with jitter (`Retry-After` aware) + checkpointed `file_units`/`records` so retries never repeat completed invoices. |
| **Spreadsheet type mangling** (`"00142"` -> `142`, floats `19.990000000002`, scientific notation) | **High / Medium** | Read CSVs with `dtype=str`; convert Excel cells via exact formatted strings into `Decimal`; match leading-zero numeric cores in cross-check Tier 1. |
| **Prompt injection or stored XSS via uploaded files** | **Medium / High** | Escape/strip literal `</document>` tags in untrusted text before inserting into `app/prompts/extraction.md`; enforce strict `google-genai` `response_schema`; serve raw downloads behind `X-API-Key` with `attachment` + `nosniff`. |
| **Accidental `PyMuPDF` transitive install** | **Low / High** | Explicitly exclude `PyMuPDF` in `pyproject.toml` and assert `"pymupdf"` is absent from installed distributions inside `tests/test_parsing.py`. |

### 6.3 Simplest Acceptable Version of Every Requirement (vs. Cut List)

| Area | Simplest Acceptable Version (Build Today) | Cut — Will NOT Fit in 1 Day |
|---|---|---|
| **Auth & Security** | `X-API-Key` header check (`secrets.compare_digest`) on every route except `/api/v1/health`; `<document>` boundary sanitization; magic-byte check; `nosniff` attachment downloads. | Multi-user login UI, OAuth/OIDC, JWT refresh sessions, role-based access control (RBAC). |
| **PDF & Image OCR** | `pdfplumber` text first; per-page fallback to `pypdfium2` (200 DPI grayscale) + OpenCV (upscale, grayscale, denoise, deskew, threshold) + `pytesseract` + **Gemini vision fallback on low-confidence pages/images up to `VISION_MAX_PAGES_PER_JOB`**. | Heavy GPU OCR containers (PaddleOCR/EasyOCR bloat Docker by >3 GB), unbounded vision calls on every page of a 1,000-page PDF, custom CV table-line detectors. |
| **Spreadsheets** | Header-row detector + ~40 common column aliases for ledger rows (`0` LLM calls) + pipe-table text fallback to Gemini for single-invoice template sheets. | LLM code-generation over arbitrary multi-table pivot sheets, Excel macro/formula execution (`data_only=True` cached values used instead). |
| **AI Extraction & Pacing** | **1 Gemini call per invoice** (`app/prompts/extraction.md` + `google-genai` `response_schema`), fixed request delay (`GEMINI_REQUEST_DELAY_SECONDS`) + backoff retry, `FakeGenAIClient` in tests. | Multi-invoice prompt batching (defer unless measured rate limits force it), distributed Redis Lua token buckets, multi-agent reflection loops. |
| **Validation & Cross-Check** | Pure Python `Decimal` rules (`±0.02` tolerance), `document_type`-aware required fields, SQL-indexed 3-tier `pdf_to_pdf` and `pdf_to_excel` matcher. | Line-item fuzzy matching across PDF and Excel (header-level cross-check covers primary AP reconciliation cleanly), live FX rate conversion. |
| **Search** | Single `/api/v1/search` endpoint combining SQL facet filters, Postgres `tsvector` + `pg_trgm`, and `pgvector` `vector(768)` HNSW cosine similarity via Reciprocal Rank Fusion. | Separate Elasticsearch/Qdrant cluster, sub-page chunk RAG citations (1 vector per invoice/receipt record is cleaner and faster). |
| **Frontend** | Single-page React + Vite + TS app with top-bar API key input + 4 components: `UploadPanel` (dropzone + polled progress + reprocess), `SearchFilters`, `RecordsTable`, `RecordDrawer` (evidence + issues + cross-checks + edit form). | Interactive PDF bounding-box canvas, login/account management screens, analytics chart dashboards, WebSockets. |
| **Evaluation & Demo** | `scripts/generate_fixtures.py` builds ~35 labeled test docs (including degraded low-OCR scans) + `scripts/evaluate.py` measures actual field accuracy, latency, success/failure rates, API calls, and 1,000-page RSS into `docs/evaluation.md`; 4-min screen capture. | Scraping external datasets with murky licenses, polished edited marketing video. |

### 6.4 1-Day Build Sequence (Timeboxed Execution Steps)

1. **Step 1 (~1.5h) — Scaffolding, Docker Compose, DB Schema & API Key Guard**: `pyproject.toml`, `Dockerfile`, `docker-compose.yml`, `.env.example`, `app/config.py`, `app/db.py`, `app/models.py`, Alembic `0001_initial_schema.py`, `require_api_key` in `app/api/deps.py`, unauthenticated `GET /api/v1/health`. Verify `docker compose up` + migrations.
2. **Step 2 (~2.5h) — Parsing & Multi-Invoice Splitting**: `sniff.py`, `ocr.py` (OpenCV + Tesseract confidence + `needs_vision` flag), `pdf.py` (25-page window + OCR gate + single-page PNG helper), `spreadsheet.py` (ledger + template modes), `splitter.py` + `tests/test_parsing.py` & `tests/test_splitter.py`.
3. **Step 3 (~2.0h) — Gemini Client (Fixed Delay + Backoff) & Single-Invoice Text/Vision Extractor**: `schemas.py`, `extraction/client.py` (`GoogleGenAIClient` with `GEMINI_REQUEST_DELAY_SECONDS` + backoff retry, `FakeGenAIClient`), `extraction/extractor.py` (1 call per invoice, `<document>` sanitization, `Part.from_bytes` vision fallback capped by `VISION_MAX_PAGES_PER_JOB`) + `tests/test_extraction.py`.
4. **Step 4 (~2.0h) — Validation, Duplicates, Cross-Checking & Search**: `validation/{rules,duplicates,crosscheck}.py`, `search/{embeddings,query}.py` + `tests/test_validation.py` & `tests/test_crosscheck.py`.
5. **Step 5 (~2.0h) — Worker Pipeline & Authenticated FastAPI Endpoints**: `worker/{queue,tasks}.py`, `api/{files,records,search}.py`, `main.py` + `tests/test_api.py` (including `401` auth checks on every protected route).
6. **Step 6 (~2.5h) — React + Vite + TS Frontend**: API key bar, `UploadPanel`, `SearchFilters`, `RecordsTable`, `RecordDrawer`, Nginx/Docker wiring, end-to-end smoke check.
7. **Step 7 (~2.0h) — Labeled Evaluation Benchmark, `README.md` & Walkthrough Prep**: `scripts/generate_fixtures.py`, live run of `scripts/evaluate.py` -> `docs/evaluation.md` (replacing all memory & API-call estimates with measured numbers), `README.md` (setup, architecture, AI prompts & disclosure), final `git status` secret/ignore audit, and 4-minute walkthrough recording checklist.
