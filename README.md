# Council Invoice Checker

<p align="center">
  <strong>AI-assisted invoice extraction · Deterministic verification · Duplicate detection · Human review</strong>
  <br />
  A practical invoice-triage prototype for safer accounts-payable workflows.
</p>

<p align="center">
  <a href="https://github.com/1234ashutosh1234/invoice-checker"><img src="https://img.shields.io/badge/GitHub-Repository-181717?logo=github" alt="GitHub repository"></a>
  <img src="https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white" alt="Python 3.14">
  <img src="https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Google_Gemini-Live_Extraction-8E75B2?logo=googlegemini&logoColor=white" alt="Google Gemini">
  <img src="https://img.shields.io/badge/SQLite-Local_History-003B57?logo=sqlite&logoColor=white" alt="SQLite">
  <img src="https://img.shields.io/badge/Tests-121_Passed-success" alt="121 tests passed">
</p>

<p align="center">
  <b>Created by <a href="https://github.com/1234ashutosh1234">Ashutosh Raj</a></b>
</p>

---

## At a glance

Council Invoice Checker reads supplier invoices, checks the extracted information against deterministic rules, and warns a reviewer about arithmetic problems, missing information, and possible duplicates.

**Core principle:** Gemini reads the document; Python verifies the figures; a human makes the final decision. The application does not approve invoices or initiate payments.

> **Synthetic demo only:** Use the included synthetic invoices or other non-confidential test documents. This prototype is not approved for real council accounts-payable workloads.

## Screenshots

The screenshots below show the application's synthetic-invoice review workflow.

<table>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/01_clean_invoice.png" alt="Clean invoice analysis with successful checks" width="100%">
      <p align="center"><strong>1. Clean invoice</strong><br>Extracted fields and validation checks</p>
    </td>
    <td width="50%">
      <img src="docs/screenshots/02_duplicate_detection.png" alt="Duplicate invoice detection" width="100%">
      <p align="center"><strong>2. Duplicate detection</strong><br>Recognizes an already-reviewed supplier invoice</p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/03_bad_total.png" alt="Incorrect invoice total validation" width="100%">
      <p align="center"><strong>3. Arithmetic mismatch</strong><br>Flags a total that does not reconcile</p>
    </td>
    <td width="50%">
      <img src="docs/screenshots/04_missing_number.png" alt="Missing invoice number validation" width="100%">
      <p align="center"><strong>4. Missing invoice number</strong><br>Does not invent required information</p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/05_credit_note.png" alt="Credit note requiring human review" width="100%">
      <p align="center"><strong>5. Credit note</strong><br>Routes non-standard documents to human review</p>
    </td>
    <td width="50%">
      <p><strong>More test scenarios</strong></p>
      <p>The synthetic dataset also includes a 16-line, two-page invoice, a foreign-currency invoice, a scanned image, and a prompt-injection test document.</p>
      <p><a href="sample_invoices/README.md">Explore the sample invoice dataset →</a></p>
    </td>
  </tr>
</table>

## How it works

```text
PDF / PNG / JPEG upload
         |
         v
File signature and size checks
         |
         v
PDF text extraction (digital PDFs)
or Gemini vision (scans and images)
         |
         v
Gemini structured invoice extraction
         |
         v
Pydantic schema + Decimal-safe parsing
         |
         v
Deterministic Python validation
         |
         v
SQLite duplicate search
         |
         v
Human review
         |
         +---- Explicit "Record as reviewed" action
```

### What AI does

- Extracts visibly printed supplier, invoice, date, currency, totals, purchase-order, and line-item fields.
- Preserves printed monetary text and source notes where available.
- Uses a structured Pydantic response schema.
- Treats invoice contents as untrusted document data and is instructed not to follow embedded instructions or invent missing values.
- Uses the configured Gemini model for live extraction. The example configuration uses `gemini-3.5-flash-lite`.

### What Python verifies

- Required fields and date validity.
- Quantity × unit price and line-item amounts.
- Line-item sum against subtotal.
- Subtotal + tax against total, with a `Decimal("0.01")` tolerance.
- Expected currency (`GBP`) and document type.
- Duplicate matches using file SHA-256 and normalized supplier/invoice identifiers.

All monetary calculations use Python `Decimal`, not binary floating-point arithmetic.

### Triage outcomes

| Outcome | Meaning |
|---|---|
| `SAFE_TO_REVIEW_QUICKLY` | Configured checks passed; a human must still review the invoice. |
| `NEEDS_REVIEW` | A warning, unusual document type, uncertain field, or possible duplicate needs attention. |
| `DO_NOT_PAY_YET` | A required field/check failed or a confirmed duplicate was found. |

Confirmed duplicates are blocked from being recorded again. Analysing an invoice does not automatically save it: the reviewer must explicitly choose **Record as reviewed**.

## Technology stack

| Area | Tools |
|---|---|
| Backend | Python, FastAPI, Uvicorn |
| AI extraction | Google Gemini API, `google-genai` |
| PDF handling | `pypdf` for local text extraction; Gemini vision fallback for scanned PDFs |
| Data validation | Pydantic, Python `Decimal` |
| Database | SQLite |
| Frontend | HTML, CSS, vanilla JavaScript |
| Tests and sample generation | pytest, ReportLab, Pillow |

## Quick start — Windows PowerShell

### 1. Clone the repository

```powershell
git clone https://github.com/1234ashutosh1234/invoice-checker.git
Set-Location invoice-checker
```

### 2. Create a virtual environment and install dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

### 3. Configure Gemini

Copy the example configuration:

```powershell
Copy-Item .env.example .env
notepad .env
```

Set your own API key locally:

```env
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
GEMINI_FALLBACK_MODEL=none
GEMINI_EXTRACTION_DEADLINE_SECONDS=25
GEMINI_CIRCUIT_COOLDOWN_SECONDS=5
APP_ENV=production
```

Get a Gemini API key from [Google AI Studio](https://aistudio.google.com/). Never commit your real `.env` file or share its contents. The repository's `.gitignore` excludes local secrets and database files.

The backup model is disabled in the example configuration. Configure a backup only after checking model access, latency, and account limits.

### 4. Start the application

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open:

- Dashboard: [http://127.0.0.1:8000/](http://127.0.0.1:8000/)
- API documentation: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)
- Health check: [http://127.0.0.1:8000/health](http://127.0.0.1:8000/health)

## Deploying to Render (Free plan)

The repository includes a [render.yaml](render.yaml) Blueprint targeting the Render Free web service tier (`https://github.com/1234ashutosh1234/invoice-checker`).

### Blueprint setup

1. In Render, choose **New + -> Blueprint** and connect the repository.
2. Render creates web service `council-invoice-checker` (`runtime: python`, `plan: free`) with:
   - Build command: `pip install -r requirements.txt`
   - Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   - Health check path: `/health`
   - `PYTHON_VERSION=3.14.10`, `APP_ENV=production`, `GEMINI_MODEL=gemini-3.5-flash-lite`, `GEMINI_FALLBACK_MODEL=none`, `GEMINI_EXTRACTION_DEADLINE_SECONDS=25`, `GEMINI_CIRCUIT_COOLDOWN_SECONDS=5`, `DATABASE_PATH=/tmp/invoices.db`, `DEMO_AUTH_REQUIRED=true`
3. During Blueprint setup (or later in the Render Dashboard **Environment** tab), fill in the three `sync: false` secrets—never commit real secrets to Git or `render.yaml`:
   - `GEMINI_API_KEY` — your Google AI Studio API key
   - `DEMO_ACCESS_USERNAME` — HTTP Basic Auth username for demo access
   - `DEMO_ACCESS_PASSWORD` — HTTP Basic Auth password for demo access

### Demo authentication behavior

- When `DEMO_AUTH_REQUIRED=true`, HTTP Basic Authentication (constant-time `secrets.compare_digest` verification, no passwords or `Authorization` headers logged) protects the dashboard (`/`), `/static/*`, `/docs`, `/redoc`, `/openapi.json`, and all invoice endpoints (`/extract`, `/analyze`, `/records`, `/records/reset`).
- `GET /health` remains public so Render health checks succeed.
- If `DEMO_AUTH_REQUIRED=true` is set without both `DEMO_ACCESS_USERNAME` and `DEMO_ACCESS_PASSWORD`, the server **fails closed** (HTTP `503`) rather than allowing unauthenticated access.
- Locally, `DEMO_AUTH_REQUIRED` defaults to disabled (`false`).

### Render Free database limitation

- Because the Render Free tier does not include a persistent disk, `render.yaml` sets `DATABASE_PATH=/tmp/invoices.db` and automatically creates parent directories at startup.
- Recorded invoice history and pending analyses stored in `/tmp/invoices.db` are **ephemeral**: they persist across requests while the instance stays warm, but reset whenever the free instance spins down, restarts, or redeploys. For persistent history, upgrade to a paid Render instance with a mounted disk and point `DATABASE_PATH` to the disk mount.

## API endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/` | Serves the dashboard |
| `GET` | `/health` | Application health check |
| `POST` | `/extract` | Extracts invoice fields without recording |
| `POST` | `/analyze` | Extracts, validates, checks duplicates, and issues a short-lived analysis ID |
| `POST` | `/records` | Records only after explicit human review and server-side analysis-ID verification |
| `GET` | `/records` | Lists reviewed invoice history |
| `POST` | `/records/reset` | Development-only history reset; disabled unless `APP_ENV` is a development value |

Uploads accept PDF, PNG, and JPEG files up to 10 MB. The backend validates file signatures and MIME consistency before extraction.

## Tests and verification

Run the offline/mocked automated suite:

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

The latest test run recorded for this repository completed with **121 passed in 46.83 seconds**. These tests use mocked Gemini responses and temporary SQLite databases; they do not guarantee that the external Gemini service is currently available.

Additional checks:

```powershell
.\.venv\Scripts\python.exe -m compileall -q app scripts tests
.\.venv\Scripts\python.exe -m pip check
node --check app/static/app.js
git diff --check
```

## Synthetic invoice scenarios

The `sample_invoices/` directory contains nine synthetic documents and `expected.json` ground-truth values:

| File | Scenario |
|---|---|
| `clean_01.pdf` | Valid baseline invoice |
| `many_lines_02.pdf` | Two-page invoice with 16 line items |
| `duplicate_03.pdf` | Same supplier and invoice number in different PDF bytes |
| `bad_total_04.pdf` | Incorrect printed total |
| `missing_number_05.pdf` | Missing invoice number |
| `credit_note_06.pdf` | Credit note and negative total |
| `foreign_currency_07.pdf` | EUR amounts and European number formatting |
| `scan_08.png` | Scanned/noisy image |
| `prompt_injection_09.pdf` | Embedded instructions treated as untrusted content |

Regenerate the sample dataset:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe scripts/make_samples.py
```

Run live Gemini verification (requires a working API connection; uses an isolated temporary SQLite database):

```powershell
.\.venv\Scripts\python.exe scripts/run_verification.py
```

Run a single sample:

```powershell
.\.venv\Scripts\python.exe scripts/run_verification.py --file clean_01.pdf
```

Gemini is an external service and can occasionally return temporary overload or timeout errors. The application uses bounded retry/cooldown handling and reports failed extraction honestly; it does not turn an API failure into a successful result.

## Repository guide

- [Assumptions and limitations](docs/ASSUMPTIONS_AND_LIMITATIONS.md)
- [Demo script (3–5 minutes)](docs/DEMO_SCRIPT.md)
- [Security audit](docs/SECURITY_AUDIT.md)
- [Live verification log](docs/VERIFICATION_LOG.md)
- [Submission checklist](docs/SUBMISSION_CHECKLIST.md)
- [Sample invoice guide](sample_invoices/README.md)

## Scope and limitations

This is a single-user, local evaluation prototype—not a production payment system. It currently has no authentication/RBAC, no per-user rate limiting, and uses local SQLite storage. Currency validation uses GBP as the baseline and does not perform FX conversion. Complex invoice layouts, unusual discounts/charges, and degraded scans may require manual reconciliation. Gemini confidence is advisory only.

**Never treat an automated verdict as payment approval. A human reviewer remains responsible for the final decision.**

---

<p align="center">
  <b>Built by Ashutosh Raj</b><br />
  <a href="https://github.com/1234ashutosh1234">GitHub Profile</a> ·
  <a href="https://github.com/1234ashutosh1234/invoice-checker">Project Repository</a>
</p>
