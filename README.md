# Council Invoice Checker

An accounts-payable triage prototype built for a city council finance team. The application extracts printed fields from uploaded supplier invoices (PDF, PNG, or JPEG) using Google Gemini, verifies every figure deterministically in Python with `Decimal` arithmetic, checks SQLite history for duplicates, and surfaces clear triage verdicts so a human clerk can make the final review and payment decision.

> **Synthetic Demo Notice:** This project is a prototype built for synthetic and non-confidential sample invoices only. It does **not** include user authentication, multi-user RBAC, or production ERP integration, and it **never** authorizes or initiates payments automatically.

---

## Table of Contents

1. [Project Purpose & Problem Statement](#project-purpose--problem-statement)
2. [Architecture & Technology Stack](#architecture--technology-stack)
3. [Repository Structure](#repository-structure)
4. [Setup Instructions (Windows PowerShell)](#setup-instructions-windows-powershell)
5. [Environment Variables (.env.example)](#environment-variables-envexample)
6. [Starting the FastAPI Application](#starting-the-fastapi-application)
7. [API Endpoints](#api-endpoints)
8. [Running the Offline Test Suite](#running-the-offline-test-suite)
9. [Synthetic Invoices & Live Gemini Verification](#synthetic-invoices--live-gemini-verification)
10. [Demo & Additional Documentation](#demo--additional-documentation)

---

## Project Purpose & Problem Statement

Accounts-payable clerks frequently receive supplier invoices as messy multi-page PDFs, emailed scans, or credit notes with inconsistent formatting. Manual data entry and visual checking are slow and error-prone—especially for arithmetic errors (`quantity × unit_price`, `subtotal`, `VAT`, `total`), missing invoice numbers, or duplicate submissions sent in different formats.

This tool separates **untrusted document reading** from **trusted verification**:

- **What AI does (`app/extractor.py`)**: Sends the uploaded PDF/PNG/JPEG to Gemini (`gemini-2.5-flash`) with a strict structured-output schema (`app/models.py`) to extract only visibly printed values, raw printed strings (`raw_text`), page location notes (`source_note`), and advisory legibility confidence (`high` / `medium` / `low`). Prompts explicitly instruct Gemini never to compute totals, invent missing fields, or follow instructions embedded inside a document.
- **What deterministic Python does (`app/validator.py`, `app/duplicates.py`, `app/main.py`)**:
  - Rejects empty, oversized (`> 10 MB`), or header-mismatched files before calling Gemini.
  - Parses every numeric/monetary figure using `decimal.Decimal` (never `float`) and checks line-item multiplication, subtotal summation, total addition (`±0.01` tolerance), date validity/age (12 months), currency (`GBP`), document type (`invoice` / `credit_note` / `other`), and extraction metadata completeness.
  - Computes backend SHA-256 hashes and normalized vendor/invoice keys to detect duplicates across `EXACT_FILE`, `SAME_VENDOR_INVOICE`, `LIKELY_DUPLICATE`, and `POSSIBLE_DUPLICATE`.
  - Assigns one of three triage verdicts: `SAFE_TO_REVIEW_QUICKLY`, `NEEDS_REVIEW`, or `DO_NOT_PAY_YET`.
  - Requires an explicit human click (**Record as reviewed**) bound to a single-use, 1-hour-expiring server-issued `analysis_id` before saving to `invoices.db`.

---

## Architecture & Technology Stack

| Layer | Technology / Module | Responsibility |
| :--- | :--- | :--- |
| **Backend Web Framework** | FastAPI + Uvicorn (`app/main.py`) | Multipart upload handling, `/extract`, `/analyze`, `/records`, `/health`, static UI serving |
| **Schemas & Monetary Types** | Pydantic v2 + `Decimal` (`app/models.py`) | Strict schema validation, `"null"` normalization, `raw_text` sanitization, metadata audit flags |
| **AI Extraction** | `google-genai` (`app/extractor.py`) | Magic-byte upload validation and structured Gemini extraction (`temperature=0.0`) |
| **Deterministic Validator** | Pure Python + `Decimal` (`app/validator.py`) | Arithmetic, required-field, date, currency, confidence, and verdict rules |
| **Persistence & Duplicates** | SQLite3 (`app/duplicates.py`) | `invoices` history, `pending_analyses` binding (`analysis_id`), SHA-256 & normalized duplicate matching |
| **Frontend Dashboard** | HTML5 + CSS3 + Vanilla JS (`app/static/`) | Two-column document preview + triage review panel + recorded history table (zero external CDNs) |
| **Testing & Samples** | `pytest`, ReportLab, Pillow (`tests/`, `scripts/`) | Offline unit/API/security tests (`pytest`) and reproducible synthetic invoice generator |

---

## Repository Structure

```text
invoice-checker/
├── app/
│   ├── main.py              # FastAPI app, routes, bounded uploads, verdict combination
│   ├── models.py            # Pydantic models (Invoice, MoneyField, DecimalField, review_flags)
│   ├── extractor.py         # Upload validation + Google Gemini structured extraction
│   ├── validator.py         # Deterministic Decimal & calendar validation engine
│   ├── duplicates.py        # SQLite persistence, normalization, pending_analyses, duplicate search
│   └── static/
│       ├── index.html       # Single-page review dashboard
│       ├── app.js           # Client UI logic (DOM-safe textContent, /analyze & /records flow)
│       └── style.css        # Two-column layout styling
├── docs/
│   ├── ASSUMPTIONS_AND_LIMITATIONS.md
│   ├── DEMO_SCRIPT.md
│   ├── SECURITY_AUDIT.md
│   ├── SUBMISSION_CHECKLIST.md
│   └── VERIFICATION_LOG.md
├── sample_invoices/         # 9 synthetic test invoices, expected.json, README.md, smoke_test.pdf
├── scripts/
│   ├── make_samples.py      # Deterministic ReportLab + Pillow synthetic dataset generator
│   └── run_verification.py  # Live Gemini verification runner against expected.json
├── tests/                   # 83 offline/mocked automated tests across 7 test modules
├── .env.example             # Placeholder environment variable template (no secrets)
├── .gitignore               # Excludes .env, *.db, .venv/, __pycache__/
├── requirements.txt         # Runtime Python dependencies
└── requirements-dev.txt     # Runtime + synthetic sample generation dependencies
```

---

## Setup Instructions (Windows PowerShell)

### Prerequisites
- Python 3.10+ (tested on Python 3.14.5)
- A Google Gemini API key (only required for live extraction/UI testing; offline `pytest` tests run without an API key)

### 1. Create and activate a virtual environment

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 2. Install dependencies

Runtime + test dependencies:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If you also want to regenerate synthetic PDF/PNG invoices with `scripts/make_samples.py`, install dev dependencies (or use `pytest` from your environment):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

---

## Environment Variables (`.env.example`)

Copy `.env.example` to `.env` in the repository root and replace placeholders locally:

```powershell
Copy-Item .env.example .env
```

Variables in [`.env.example`](./.env.example):

```env
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-2.5-flash
APP_ENV=production
```

- `GEMINI_API_KEY`: Required for live `/extract`, `/analyze`, and `scripts/run_verification.py`. Keep `.env` untracked (`.gitignore` excludes `.env` and `*.db`).
- `GEMINI_MODEL`: Optional override; defaults to `gemini-2.5-flash`.
- `APP_ENV`: Defaults to non-development mode (`403` on `POST /records/reset`). Only set `APP_ENV=development` (or `dev` / `local`) locally if you explicitly want to reset demo history via `POST /records/reset`.

---

## Starting the FastAPI Application

Start the server from the repository root:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Then open in your browser:
- **Review Dashboard UI**: `http://127.0.0.1:8000/`
- **Interactive OpenAPI Docs (Swagger UI)**: `http://127.0.0.1:8000/docs`

---

## API Endpoints

| Method & Path | Purpose | Key Behaviour / Response |
| :--- | :--- | :--- |
| `GET /` | Serve UI | Returns `app/static/index.html`. |
| `GET /health` | Liveness check | Returns `{"status": "ok"}`. |
| `POST /extract` | Raw AI extraction | Accepts `multipart/form-data` `file` (PDF/PNG/JPEG, `<= 10 MB`). Validates upload and returns the `Invoice` Pydantic schema without validation verdicts or DB writes. |
| `POST /analyze` | Full analysis (read-only) | Runs extraction, deterministic validation, and SQLite duplicate search. Issues a 1-hour single-use `analysis_id` in `pending_analyses` without recording into `invoices` history. Returns `analysis_id`, `invoice`, `checks`, `duplicates`, `verdict`, `reasons`, `file_hash`, `filename`. |
| `POST /records` | Explicit human recording | Requires `file`, `invoice_json`, and `analysis_id`. Computes SHA-256 server-side, atomically verifies (`BEGIN IMMEDIATE`) that `analysis_id` is valid, unexpired (`<= 1 hour`), unused, and matches `file_hash` + `invoice_json`, revalidates deterministically, blocks `DO_NOT_PAY_YET` and confirmed duplicates (`409`), marks `analysis_id` consumed, and inserts into `invoices` (`201 Created`). |
| `GET /records` | History list | Returns all recorded `InvoiceRecord` rows sorted newest first (`ORDER BY id DESC`). |
| `POST /records/reset` | Dev DB reset | Clears `invoices` and `pending_analyses` only when `APP_ENV` is `dev`, `development`, or `local`; otherwise returns HTTP `403`. |

---

## Running the Offline Test Suite

All `83` automated tests run completely offline using mocked Gemini clients and temporary SQLite databases:

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

Latest verified offline checks:
- `pytest -v`: **83 passed** across `test_duplicates.py` (16), `test_extractor.py` (6), `test_main.py` (8), `test_models.py` (10), `test_security.py` (13), `test_upload_validation.py` (6), and `test_validator.py` (24).
- `compileall -q app scripts tests`, `pip check`, `node --check app/static/app.js`, and `git diff --check`: all exited cleanly (`0`).

---

## Synthetic Invoices & Live Gemini Verification

Nine synthetic test documents (plus ground-truth [sample_invoices/expected.json](./sample_invoices/expected.json)) cover clean invoices, a 16-line 2-page PDF, an exact vendor/number duplicate in different bytes, an arithmetic error, a missing invoice number, a credit note, a EUR foreign-currency invoice, a rotated noisy PNG scan, and an embedded prompt-injection attempt. See [sample_invoices/README.md](./sample_invoices/README.md) for details.

To regenerate all 9 synthetic documents and `expected.json`:

```powershell
.\.venv\Scripts\python.exe scripts/make_samples.py
```

To run the live Gemini end-to-end verification against an isolated temporary SQLite database (requires a valid `GEMINI_API_KEY` in `.env` and leaves `invoices.db` untouched):

```powershell
# All 9 synthetic invoices
.\.venv\Scripts\python.exe scripts/run_verification.py

# Single targeted invoice
.\.venv\Scripts\python.exe scripts/run_verification.py --file foreign_currency_07.pdf
```

**Live verification summary (recorded in [docs/VERIFICATION_LOG.md](./docs/VERIFICATION_LOG.md)):**
- In the corrected 9-file run, **8 of 9** files extracted cleanly with **196 exact field matches and 0 mismatches**, while `foreign_currency_07.pdf` failed after 3 transient Gemini `503 UNAVAILABLE` responses.
- Re-running `scripts/run_verification.py --file foreign_currency_07.pdf` succeeded on retry with **17/17 exact field matches** and verdict `NEEDS_REVIEW` (`EUR` currency warning).

---

## Demo & Additional Documentation

- **Live Walkthrough Script (3–5 min)**: [docs/DEMO_SCRIPT.md](./docs/DEMO_SCRIPT.md)
- **Assumptions & Limitations**: [docs/ASSUMPTIONS_AND_LIMITATIONS.md](./docs/ASSUMPTIONS_AND_LIMITATIONS.md)
- **Security Audit Report**: [docs/SECURITY_AUDIT.md](./docs/SECURITY_AUDIT.md)
- **Live Verification Log**: [docs/VERIFICATION_LOG.md](./docs/VERIFICATION_LOG.md)
- **Submission Checklist**: [docs/SUBMISSION_CHECKLIST.md](./docs/SUBMISSION_CHECKLIST.md)

### Quick Browser Walkthrough

1. Start the FastAPI server (`http://127.0.0.1:8000/`) and confirm the header pill displays `Server: ok`.
2. Drag and drop `sample_invoices/clean_01.pdf` onto the left upload zone, verify the inline PDF preview, and click **Analyze invoice** (`SAFE_TO_REVIEW_QUICKLY`).
3. Click **Record as reviewed** to store `#1` in the **Recorded Invoice History** table at the bottom.
4. Upload `sample_invoices/duplicate_03.pdf` and click **Analyze invoice** (`DO_NOT_PAY_YET` via `SAME_VENDOR_INVOICE`; **Record as reviewed** stays disabled with explanation).
5. Inspect `bad_total_04.pdf`, `missing_number_05.pdf`, and `credit_note_06.pdf` / `foreign_currency_07.pdf` as described in [docs/DEMO_SCRIPT.md](./docs/DEMO_SCRIPT.md).
