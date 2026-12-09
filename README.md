# The Invoice That Almost Got Paid: Ashutosh Raj

<p align="center">
  <strong>AI-assisted invoice extraction · Deterministic verification · Duplicate detection · Human review</strong>
  <br />
  A practical invoice-triage prototype built to stop bad totals, missing references, and duplicate supplier invoices before payment.
</p>

<p align="center">
  <a href="https://github.com/1234ashutosh1234/invoice-checker"><img src="https://img.shields.io/badge/GitHub-Repository-181717?logo=github" alt="GitHub repository"></a>
  <a href="https://council-invoice-checker.onrender.com"><img src="https://img.shields.io/badge/Render-Live\_Demo-46E3B7?logo=render\&logoColor=black" alt="Live Demo on Render"></a>
  <img src="https://img.shields.io/badge/Python-3.14-3776AB?logo=python\&logoColor=white" alt="Python 3.14">
  <img src="https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi\&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Google\_Gemini-gemini--3.5--flash--lite-8E75B2?logo=googlegemini\&logoColor=white" alt="Google Gemini">
  <img src="https://img.shields.io/badge/SQLite-History\_%26\_Duplicates-003B57?logo=sqlite\&logoColor=white" alt="SQLite">
  <img src="https://img.shields.io/badge/Offline\_Tests-125\_Passed-success" alt="125 offline tests passed">
</p>

> \*\*Synthetic demo only:\*\* Use the included synthetic invoices (`sample\_invoices/`) or non-confidential test documents. Do not upload real supplier, personal, or confidential council invoice data.

\---

## The problem, in my words

Accounts-payable teams receive supplier invoices in inconsistent layouts—clean multi-item PDFs, messy multi-page tables, rotated scans, foreign-currency formats, and credit notes—and under time pressure it is easy for a subtle error to slip through:

* **Silent arithmetic mistakes:** A supplier prints line items and VAT accurately, yet the printed total is £30 higher (or wrong due to manual editing).
* **Duplicate submissions:** The same invoice arrives twice—either as an identical file re-upload or re-exported with a different PDF layout and file hash.
* **Incomplete or unusual documents:** Missing invoice numbers, negative credit notes, or non-GBP invoices get keyed into a ledger without flagging review.
* **Unreliable AI over-trust:** Handing verification purely to an LLM risks hallucinated missing fields, floating-point rounding drift, or prompt instructions hidden inside an invoice trying to force a "SAFE / PAID" status.

My goal was to build a **human-in-the-loop triage assistant** where **AI only reads visibly printed content**, **deterministic Python verifies every rule in `Decimal`**, **SQLite catches duplicates before recording**, and **a human reviewer always makes the final decision**—never automating approval or payment.

\---

## Questions I asked (and the answers), and questions I'd still ask

No council accounts-payable team was interviewed during this assignment, so real-world answers to operational questions were **not provided**. Rather than pretending answers existed, I separated:

1. Facts explicitly given in *"The Invoice That Almost Got Paid"* assignment brief.
2. Unanswered operational questions I would ask council staff before production rollout.
3. Explicit prototype assumptions implemented in code.

Key questions documented in full in [docs/QUESTIONS\_AND\_ASSUMPTIONS.md](docs/QUESTIONS_AND_ASSUMPTIONS.md):

* Which invoice formats and scan/photo quality are encountered in daily operations?
* Which fields (such as PO numbers, bank details, VAT IDs, or cost-centre codes) are strictly mandatory?
* How should standalone shipping charges, invoice-level discounts, retentions, and mixed VAT rates be reconciled?
* What is the council's review policy for credit notes and non-GBP invoices?
* What defines a true duplicate across recurring retainers, parent/subsidiary vendors, and multi-year history?
* What ERP / finance ledger exists, and how should PO matching or approved exports work?
* What council SSO/RBAC authentication, audit trail, and multi-year data retention policies apply?
* What daily/peak invoice volume, batch-processing model, and latency SLAs are expected?

\---

## Assumptions I made

Every operational assumption is recorded in [docs/QUESTIONS\_AND\_ASSUMPTIONS.md](docs/QUESTIONS_AND_ASSUMPTIONS.md) and [docs/ASSUMPTIONS\_AND\_LIMITATIONS.md](docs/ASSUMPTIONS_AND_LIMITATIONS.md):

1. **Advisory triage only — never auto-pay:** Verdicts (`SAFE\_TO\_REVIEW\_QUICKLY`, `NEEDS\_REVIEW`, `DO\_NOT\_PAY\_YET`) prioritize human inspection; the app never approves invoices or triggers payments.
2. **Explicit human recording:** Uploading or analyzing an invoice (`POST /analyze`) never saves it to reviewed history (`invoices`). A clerk must review the side-by-side preview and click **Record as reviewed** (`POST /records`), backed by a server-issued, single-use, 1-hour-expiring `analysis\_id` bound to the document's SHA-256 hash.
3. **GBP baseline without FX conversion:** `EXPECTED\_CURRENCY = "GBP"`. Non-GBP invoices (e.g., `EUR`) preserve printed `raw\_text` and normalized `Decimal` figures, pass internal math checks, and warn (`NEEDS\_REVIEW`) without currency conversion.
4. **Exact `Decimal` single-summary accounting:** All monetary validation uses Python `decimal.Decimal` (`float` rejected in `DecimalField`), checking `qty × unit\_price == amount`, `sum(amounts) == subtotal`, and `subtotal + tax == total` with `±Decimal("0.01")` tolerance. Unmodeled charges (standalone shipping, discounts, multi-rate VAT) fail arithmetic checks so humans inspect them.
5. **Strict file \& prompt-injection boundaries:** Accepts PDF, PNG, and JPEG up to 10 MB verified by magic-byte signatures; AI confidence is advisory only (`review\_flags` automatically downgrade `high` confidence and block `SAFE\_TO\_REVIEW\_QUICKLY`); embedded document text is fenced inside `<UNTRUSTED\_DOCUMENT\_TEXT>` tags and cannot influence deterministic verdicts.

\---

## What I built and how to run it

### Screenshots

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
      <p><strong>Full 9-file synthetic suite</strong></p>
      <p>Also covers a 16-line 2-page PDF, European EUR formatting, a 3°-rotated noisy PNG scan, and a prompt-injection invoice.</p>
      <p><a href="sample\_invoices/README.md">Explore the sample invoice dataset →</a></p>
    </td>
  </tr>
</table>

### Architecture \& workflow

```text
PDF / PNG / JPEG upload
         |
         v
File signature \& 10 MB size checks (app/extractor.py)
         |
         v
Digital PDF text fast path (pypdf, fenced untrusted tags)
or multimodal Gemini vision (scanned PDFs \& PNG/JPEG)
         |
         v
Gemini structured extraction (gemini-3.5-flash-lite, response\_schema=Invoice)
         |
         v
Pydantic validation + Decimal parsing + metadata audit (app/models.py)
         |
         v
Deterministic Python validation (app/validator.py)
         |
         v
SQLite duplicate search (app/duplicates.py: EXACT\_FILE, SAME\_VENDOR\_INVOICE,
LIKELY\_DUPLICATE, POSSIBLE\_DUPLICATE)
         |
         v
Verdict + single-use analysis\_id returned for human review
         |
         +---- Explicit "Record as reviewed" -> atomic POST /records verification
```

### Technology stack

|Layer|Choice|
|-|-|
|Backend API|Python 3.14, FastAPI, Uvicorn|
|AI Extraction|Google Gemini API (`google-genai==3.8.0`), default `gemini-3.5-flash-lite`, `GEMINI\_FALLBACK\_MODEL=none`|
|PDF Handling|`pypdf==6.19.0` local layout text extraction (`pdf\_text`); Gemini vision fallback (`pdf\_vision` / `image\_vision`)|
|Validation|Pydantic v2, Python `decimal.Decimal` (`MONEY\_TOLERANCE = Decimal("0.01")`)|
|Database|SQLite (`invoices` + `pending\_analyses` tables, `DATABASE\_PATH` configurable)|
|Frontend|HTML5, CSS3, vanilla JavaScript (`textContent`-only DOM rendering, zero `innerHTML`)|
|Tests \& Samples|pytest, ReportLab, Pillow|

### Triage verdicts

|Verdict|Trigger condition|Recording behavior|
|-|-|-|
|`SAFE\_TO\_REVIEW\_QUICKLY`|Zero validation failures, warnings, duplicates, or review flags|Reviewer can record after checking side-by-side preview|
|`NEEDS\_REVIEW`|Any warning (`EUR`, credit note, negative/zero total, >12 mo old, missing metadata/low confidence, `LIKELY\_DUPLICATE`, `POSSIBLE\_DUPLICATE`)|Reviewer can record after manual verification|
|`DO\_NOT\_PAY\_YET`|Any validation failure or confirmed duplicate (`EXACT\_FILE`, `SAME\_VENDOR\_INVOICE`)|Recording blocked for confirmed duplicates (`HTTP 409`)|

### Local setup — Windows PowerShell

1. **Clone and create a virtual environment**

```powershell
   git clone https://github.com/1234ashutosh1234/invoice-checker.git
   Set-Location invoice-checker
   python -m venv .venv
   .\\.venv\\Scripts\\Activate.ps1
   python -m pip install -r requirements.txt
   ```

2. **Configure environment variables**

```powershell
   Copy-Item .env.example .env
   notepad .env
   ```

   Fill in your own key from [Google AI Studio](https://aistudio.google.com/) (never commit `.env`):

```env
   GEMINI\_API\_KEY=your\_gemini\_api\_key\_here
   GEMINI\_MODEL=gemini-3.5-flash-lite
   GEMINI\_FALLBACK\_MODEL=none
   GEMINI\_EXTRACTION\_DEADLINE\_SECONDS=25
   GEMINI\_CIRCUIT\_COOLDOWN\_SECONDS=5
   APP\_ENV=production
   DEMO\_AUTH\_REQUIRED=false
   ```

3. **Start the server**

```powershell
   .\\.venv\\Scripts\\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
   ```

   * Dashboard: [http://127.0.0.1:8000/](http://127.0.0.1:8000/)
   * API docs: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)
   * Health check: [http://127.0.0.1:8000/health](http://127.0.0.1:8000/health)

### API endpoints

|Method|Endpoint|Purpose|
|-|-|-|
|`GET`|`/`|Serves the two-column invoice review dashboard|
|`GET`|`/health`|Public liveness probe (`{"status": "ok"}`)|
|`POST`|`/extract`|Runs upload checks and Gemini extraction without validation or DB writes|
|`POST`|`/analyze`|Full extraction, deterministic checks, duplicate search, and short-lived `analysis\_id`|
|`POST`|`/records`|Records reviewed invoice only after single-use `analysis\_id`, SHA-256, and duplicate checks|
|`GET`|`/records`|Returns recorded invoice history (`Cache-Control: no-store`)|
|`POST`|`/records/reset`|Disabled (`HTTP 403`) unless `APP\_ENV` is `dev`, `development`, or `local`|

### Deployed configuration on Render Free (`render.yaml`)

The project deploys from [render.yaml](render.yaml) on Render's Free tier (`council-invoice-checker`, Python `3.14.10`, health check `/health`) with:

* `APP\_ENV=production`
* `GEMINI\_MODEL=gemini-3.5-flash-lite`
* `GEMINI\_FALLBACK\_MODEL=none`
* `GEMINI\_EXTRACTION\_DEADLINE\_SECONDS=25`
* `GEMINI\_CIRCUIT\_COOLDOWN\_SECONDS=5`
* `DATABASE\_PATH=/tmp/invoices.db`
* `DEMO\_AUTH\_REQUIRED=false`
* `GEMINI\_API\_KEY`, `DEMO\_ACCESS\_USERNAME`, `DEMO\_ACCESS\_PASSWORD` declared with `sync: false` (never committed)

> \*\*Important public-demo \& Render Free notices:\*\*
> 1. \*\*No login enabled on public demo:\*\* Although optional constant-time HTTP Basic Authentication (`DEMO\_AUTH\_REQUIRED`) is built into \[app/main.py](app/main.py), `render.yaml` sets `DEMO\_AUTH\_REQUIRED=false`. All UI and extraction endpoints (`/`, `/extract`, `/analyze`, `/records`, `/docs`) are currently \*\*publicly accessible without login\*\*, and there is \*\*no per-IP rate limiting\*\*—so open traffic directly consumes the configured `GEMINI\_API\_KEY` quota. Only use synthetic non-confidential invoices on the demo.
> 2. \*\*Temporary `/tmp/invoices.db` storage \& cold starts:\*\* Render Free has no persistent disk. Recorded invoices and pending analysis IDs in `/tmp/invoices.db` persist only while the container remains warm and are \*\*wiped whenever the Free service spins down from inactivity, restarts, or redeploys\*\*. Cold starts after idle sleep typically take \~30–60 seconds.

\---

## How I checked it works

1. **Offline / mocked automated test suite (`125 passed in 50.02s`):**

```powershell
   .\\.venv\\Scripts\\python.exe -m pytest -v
   ```

   Covers vendor/invoice-number normalization, duplicate detection priorities, `Decimal` precision and float/NaN/Infinity rejection, all 23 deterministic validator rules, file signature/MIME spoofing/size bounds, `pending\_analyses` expiry \& atomic single-use `analysis\_id` enforcement, transient Gemini retry/deadline/`CLOSED → OPEN → HALF\_OPEN` circuit breaker recovery, `DATABASE\_PATH` directory creation, and optional Basic Auth `401`/`503` enforcement. **All 125 pytest tests use mocked Gemini responses and isolated temporary SQLite DBs—they do not test live Gemini availability.**

2. **Static \& syntax verification (all passing cleanly):**

```powershell
   .\\.venv\\Scripts\\python.exe -m compileall -q app scripts tests
   .\\.venv\\Scripts\\python.exe -m pip check
   node --check app/static/app.js
   git diff --check
   ```

3. **9 synthetic test scenarios (`sample\_invoices/`) \& truthful live Gemini verification history:**

   * Regenerate synthetic PDFs/PNG and ground-truth `expected.json`:

```powershell
     .\\.venv\\Scripts\\python.exe -m pip install -r requirements-dev.txt
     .\\.venv\\Scripts\\python.exe scripts/make\_samples.py
     ```

   * Run live verification against an isolated temporary DB (`scripts/run\_verification.py`):

```powershell
     .\\.venv\\Scripts\\python.exe scripts/run\_verification.py
     ```

   * **Full verification history (**[**docs/VERIFICATION\_LOG.md**](docs/VERIFICATION_LOG.md)**):**

     * **Full 9-file verification run (`scripts/run\_verification.py`, earlier `gemini-2.5-flash` model):** **8/9 extracted** (`196` field matches, `0` mismatches); `foreign\_currency\_07.pdf` **failed** in that full run after 3 consecutive Gemini `503 UNAVAILABLE` responses. A targeted retry (`--file foreign\_currency\_07.pdf`) subsequently succeeded with `17/17` field matches and `NEEDS\_REVIEW` (`EUR` warning).
     * **Targeted live verification (`gemini-3.5-flash-lite`, `GEMINI\_FALLBACK\_MODEL=none`):** Live CLI spot checks succeeded on `clean\_01.pdf`, `bad\_total\_04.pdf`, `missing\_number\_05.pdf`, `credit\_note\_06.pdf`, `foreign\_currency\_07.pdf`, `prompt\_injection\_09.pdf`, `duplicate\_03.pdf`, and `scan\_08.png`; `many\_lines\_02.pdf` failed one isolated CLI attempt (`503 UNAVAILABLE`, opening the 5s circuit) and succeeded on a subsequent `503 → 200 OK` SDK retry (`16` items). Live browser testing via `http://127.0.0.1:8765/` also verified `clean\_01.pdf` (`200 OK`) and `many\_lines\_02.pdf` (`502` + `Retry-After: 5` cooldown → **Try again** → `200 OK`, all `16` items extracted).

\---

## How I used AI tools

* **Development assistance:** AI coding assistants were used to help draft scaffolding, unit/API tests, security audit checks, and documentation. Every requirement, arithmetic rule, test assertion, security control, and verification metric was reviewed and verified directly by running the application, `pytest`, static checks, and inspecting actual outputs.
* **Runtime AI usage:** Google Gemini (`gemini-3.5-flash-lite` via the official `google-genai` SDK) is used at runtime **only** to extract visibly printed invoice text/fields and advisory confidence/source notes into a Pydantic `Invoice` schema. Gemini **never** computes arithmetic totals, executes validation checks, matches duplicates, or makes approval/payment decisions.

\---

## What I'd do next with more time

1. **Authentication and role-based access control (RBAC):** Integrate council SSO (OIDC / Microsoft Entra ID) with role separation between accounts-payable clerks (upload/triage), supervisors (exception/credit-note sign-off), and administrators, replacing demo Basic Auth (`DEMO\_AUTH\_REQUIRED=false`).
2. **API rate limiting and abuse prevention:** Add per-IP / per-user token-bucket rate limiting in front of `/extract` and `/analyze` (e.g., Reverse Proxy / Redis / SlowAPI) to protect Gemini API quota and cost ceilings on public or multi-user deployments.
3. **Persistent managed database:** Replace SQLite on `/tmp/invoices.db` with managed PostgreSQL (plus Alembic migrations) so reviewed invoice history, unique duplicate indexes, and audit logs survive instance restarts and support horizontal scaling.
4. **ERP integration:** Connect read-only to the council's finance/ERP system to match `purchase\_order` numbers against open POs, validate supplier master IDs/bank details, check existing posted ERP invoices, and hand off approved batches safely.
5. **More invoice formats, tax structures and OCR improvements:** Support multi-rate VAT breakdowns (`20%` + `5%` + `0%` exempt lines), invoice-level discounts, shipping/carriage lines, UBL/Peppol XML e-invoices, multi-currency FX policies, and dedicated image deskew/contrast pre-processing before vision extraction.
6. **Human feedback and immutable audit trails:** Persist reviewer identity, timestamps, review decision reasons, field-by-field clerk overrides vs. AI-extracted values, and exportable compliance audit logs.

\---

## Demo: https://council-invoice-checker.onrender.com

* **Live web application:** [https://council-invoice-checker.onrender.com](https://council-invoice-checker.onrender.com) *(Render Free tier: allow \~30–60s if waking from idle sleep; uses temporary `/tmp/invoices.db` storage and public unauthenticated demo access with `DEMO\_AUTH\_REQUIRED=false`—upload synthetic test files only).*


### Recorded 3–5 minute walkthrough

**Click the image below to watch the complete project demonstration.**

<p align="center">
  <a href="https://drive.google.com/file/d/1adNmSewkEq8AebeaOWWoAsK4fSKb1NB7/view">
    <img src="docs/screenshots/01_clean_invoice.png"
         alt="Click to watch Council Invoice Checker demo"
         width="760">
  </a>
  <br>
  <a href="https://drive.google.com/file/d/1adNmSewkEq8AebeaOWWoAsK4fSKb1NB7/view">
    <strong>▶ WATCH THE FULL COUNCIL INVOICE CHECKER DEMO</strong>
  </a>
</p>

Follow the [3–5 minute demo script](docs/DEMO_SCRIPT.md).
---

## Final Assignment Compliance Checklist

* \[x] **Public GitHub repository:** [https://github.com/1234ashutosh1234/invoice-checker](https://github.com/1234ashutosh1234/invoice-checker)
* \[x] **README:** Structured with all requested assignment sections, screenshots, architecture, local/Render instructions, and truthful limitations (`README.md`).
* \[x] **Questions and assumptions note:** [docs/QUESTIONS\_AND\_ASSUMPTIONS.md](docs/QUESTIONS_AND_ASSUMPTIONS.md) (plus [docs/ASSUMPTIONS\_AND\_LIMITATIONS.md](docs/ASSUMPTIONS_AND_LIMITATIONS.md)) clearly separating given assignment facts, unanswered questions, and implemented assumptions.
* \[x] **Verification log with at least five invoice scenarios:** [docs/VERIFICATION\_LOG.md](docs/VERIFICATION_LOG.md) covers all 9 synthetic scenarios, preserves historical `503` failures alongside targeted retries, and separates offline mocked tests (`125 passed`) from live Gemini runs.
* \[x] **Live demo:** [https://council-invoice-checker.onrender.com](https://council-invoice-checker.onrender.com) (`render.yaml` Blueprint verified).
- [x] **3–5 minute video:** [Watch the recorded demo](https://drive.google.com/file/d/1adNmSewkEq8AebeaOWWoAsK4fSKb1NB7/view).
* \[x] **AI tools disclosure:** Explicitly documented in [How I used AI tools](#how-i-used-ai-tools) above.

\---

## Repository Guide

* [Questions and assumptions](docs/QUESTIONS_AND_ASSUMPTIONS.md)
* [Assumptions and limitations](docs/ASSUMPTIONS_AND_LIMITATIONS.md)
* [Live verification log](docs/VERIFICATION_LOG.md)
* [Security audit report](docs/SECURITY_AUDIT.md)
* [3–5 minute demo script](docs/DEMO_SCRIPT.md)
* [Submission checklist](docs/SUBMISSION_CHECKLIST.md)
* [Synthetic sample dataset guide](sample_invoices/README.md)

<p align="center">
  <b>Built by Ashutosh Raj</b><br />
  <a href="https://github.com/1234ashutosh1234">GitHub Profile</a> ·
  <a href="https://github.com/1234ashutosh1234/invoice-checker">Project Repository</a>
</p>

