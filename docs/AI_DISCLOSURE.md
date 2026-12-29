# AI Disclosure

This document discloses both **AI tools used to develop this repository** and **AI models called by the application at runtime**.

---

## 1. AI-Assisted Development Tools

During development of `invoiceproof`, AI coding assistants were used as pair-programming tools under human direction:

| Tool | What It Was Used For |
|---|---|
| **Claude (claude.ai)** | Planning the roadmap, drafting and revising the task prompts (run by the project author), generating the sample documents and `scripts/make_samples.py`, and troubleshooting. |
| **Google Antigravity (Gemini 4 Neon, Carbon, and Helium)** | Design, code, tests, evaluation, and documentation. |
| **Claude Opus 5.5 (in Antigravity)** | Part of the code review, completed with Gemini 4 Carbon. |
| **Gemini API (`google-genai`)** | Used inside the application at runtime for extraction and embeddings. |

### Human Oversight & Verification
- Architectural constraints, stack choices, and security boundaries (no PyMuPDF, `Decimal` math in code, untrusted document handling, `X-API-Key` auth, `127.0.0.1` port binding, `defusedxml` XLSX parsing, `system_instruction` separation) were defined by the project author in `AGENTS.md` and task prompts.
- Every bug fix and security fix was backed by automated offline regression tests in `tests/`.
- All reported test counts, evaluation accuracy figures, latency numbers, and benchmark metrics come from actual executed runs saved in [docs/test_results.txt](test_results.txt), [docs/evaluation.md](evaluation.md), and `eval_data/*.json` — never estimated or fabricated.
- No real customer or confidential invoices were used. All datasets (`samples/` and `eval_data/`) are **synthetically generated**.

---

## 2. Runtime AI Models Used by the Application

| Purpose | Provider / SDK | Default Env Setting | Model |
|---|---|---|---|
| Structured invoice/receipt text extraction | Google Gemini (`google-genai`) | `GEMINI_MODEL` | `gemini-3.5-flash-lite` |
| Vision fallback on low-confidence OCR pages/images | Google Gemini (`google-genai`) | `GEMINI_VISION_MODEL` (falls back to `GEMINI_MODEL`) | `gemini-3.5-flash-lite` |
| 768-dimension document & query embeddings | Google Gemini (`google-genai`) | `GEMINI_EMBEDDING_MODEL` | `gemini-embedding-001` |

- Model names, timeouts, request pacing delays, retry counts, and vision page caps are all configured via environment variables (see `.env.example`).
- **Deterministic code performs all math, date validation, currency validation, duplicate detection, and cross-checking** — the LLM is instructed only to copy printed values and never calculate or guess.
- **Automated tests (`pytest`) never call the real Gemini API**; they use `FakeGenAIClient` and mocked SDK responses.
