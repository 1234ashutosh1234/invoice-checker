# Assumptions and Limitations

This document records the scope boundaries, accounting and technical assumptions, AI constraints, and security limitations of the **Council Invoice Checker** prototype.

---

## 1. Synthetic-Demo-Only Scope

- This application is a technical prototype built exclusively for **synthetic, non-confidential sample documents** (such as those in `sample_invoices/`).
- The web UI displays an explicit banner reminding users not to upload confidential council or supplier data.
- The system is **not hardened or approved for production council accounts-payable workloads**.

---

## 2. Human Review & No Automatic Payment or Approval

- Every verdict (`SAFE_TO_REVIEW_QUICKLY`, `NEEDS_REVIEW`, `DO_NOT_PAY_YET`) is an **advisory triage recommendation** to help a clerk prioritize inspection—it **never** approves an invoice, releases funds, posts to an ERP/ledger, or initiates payment.
- Analyzing an invoice (`POST /analyze`) never inserts a row into the `invoices` history table. A clerk must explicitly inspect the side-by-side document preview, checks, and warnings, then click **Record as reviewed** (`POST /records`).
- Confirmed duplicates (`EXACT_FILE`, `SAME_VENDOR_INVOICE`) and validation failures (`DO_NOT_PAY_YET`) are blocked from being recorded in both the UI and the backend (`HTTP 409` / `400`).

---

## 3. Currency Assumption (`GBP` Baseline)

- `app/validator.py` sets `EXPECTED_CURRENCY = "GBP"`.
- Invoices extracted with another ISO currency (for example `EUR` in `foreign_currency_07.pdf`) automatically receive a `warn` check (`Currency is 'EUR' instead of GBP; no currency conversion is performed.`), forcing the verdict to at least `NEEDS_REVIEW`.
- No live or historical FX conversion is performed. Non-GBP totals stored in SQLite preserve their currency code alongside the numeric `Decimal` total.

---

## 4. Supported Invoice Fields & Arithmetic Assumptions

### Extracted Schema (`app/models.py`)
- **Scalar fields**: `vendor_name`, `vendor_address`, `invoice_number`, `invoice_date`, `due_date`, `currency`, `purchase_order`, `document_type` (`invoice` | `credit_note` | `other`).
- **Monetary fields**: `subtotal`, `tax`, `total`, plus `line_items[]` (`description`, `quantity`, `unit_price`, `amount`).

### Arithmetic & Date Rules (`app/validator.py`)
- All monetary checks execute in pure Python using `decimal.Decimal` (`float` inputs are rejected in `DecimalField`).
- **Tolerance**: `MONEY_TOLERANCE = Decimal("0.01")` (one penny) is allowed when checking:
  - `quantity × unit_price == line_item.amount`
  - `sum(line_item.amount) == subtotal`
  - `subtotal + tax == total`
- **Single-total model assumptions**: The validator expects `sum(line_items) ≈ subtotal` and `subtotal + tax ≈ total`. Unmodeled invoice structures—such as standalone shipping/handling charges outside `line_items`, invoice-level percentage discounts, retentions, multi-rate VAT breakdowns, or partial/deposit payments—will trigger a `total` or `subtotal` failure (`DO_NOT_PAY_YET`) for manual reconciliation.
- **Required fields**: `vendor_name`, `invoice_number`, `invoice_date`, `currency`, and `total` must all be non-empty/present; missing any of them fails validation (`DO_NOT_PAY_YET`).
- **Date bounds**: Dates must follow ISO `YYYY-MM-DD`. Future `invoice_date` values or `due_date < invoice_date` fail (`DO_NOT_PAY_YET`). Invoices older than `MAX_INVOICE_AGE_MONTHS = 12` relative to the server date trigger a warning (`NEEDS_REVIEW`).
- **Credit notes and non-positive totals**: `document_type == "credit_note"` or `total <= 0` generates warnings (`NEEDS_REVIEW`); `document_type == "other"` fails (`DO_NOT_PAY_YET`).

---

## 5. AI Extraction Limitations & Advisory Confidence

- **Model dependency**: Live extraction depends on the external Gemini API (`gemini-2.5-flash` via `google-genai`) and network availability. Transient API capacity spikes (e.g. `503 UNAVAILABLE`, observed once across the 9-file live verification run on `foreign_currency_07.pdf` before succeeding on targeted retry) fail with HTTP `502` and require user retry.
- **Printed text only**: Gemini extracts only what is visibly printed (`temperature=0.0`). Heavily degraded scans, handwriting, multi-column anomalies, or cropped pages can cause missed or misread values.
- **Advisory confidence only**: Each field includes Gemini's `confidence` (`high` / `medium` / `low`) and `source_note`. Confidence is **advisory** and can be wrong if text is ambiguous; deterministic validation never lets `high` confidence override arithmetic, date, or duplicate failures.
- **Metadata audit safeguards (`Invoice._audit_extraction_metadata`)**: Literal `"null"` strings are normalized to `None`, unreliable/non-numeric `raw_text` is cleared and flagged, missing `source_note` or `confidence` on populated fields adds `review_flags`, and any flagged field with `high` confidence is automatically downgraded to `low`, preventing `SAFE_TO_REVIEW_QUICKLY`.
- **Prompt injection defence**: System instructions treat uploaded PDFs/images as untrusted data and tell Gemini to ignore embedded instructions (verified against `prompt_injection_09.pdf`), while all verdict/duplicate checks remain strictly deterministic. However, prompt injection defence is defence-in-depth rather than a mathematical guarantee; clerks must always verify extracted numbers against the side-by-side preview.

---

## 6. Duplicate Matching Behavior (`app/duplicates.py`)

Duplicate checks query the local SQLite database (`invoices.db`) in strict priority order:

1. **`EXACT_FILE`** *(confirmed duplicate -> `DO_NOT_PAY_YET`, recording blocked `409`)*: Exact match on backend-computed SHA-256 `file_hash`.
2. **`SAME_VENDOR_INVOICE`** *(confirmed duplicate -> `DO_NOT_PAY_YET`, recording blocked `409`)*: Exact match on `vendor_normalized` and `invoice_number_normalized`.
   - `normalize_vendor()` lowercases text, strips punctuation, and removes trailing legal suffixes (`ltd`, `limited`, `plc`, `inc`, `llc`, `llp`, `corp`, `corporation`).
   - `normalize_invoice_number()` uppercases text, removes a leading `INV` / `INVOICE` prefix only when separated or followed by a digit (preserving words like `INVENTORY-0042`), strips leading zeros per numeric segment, and retains hyphens between separate digit groups (`2026-0042` -> `2026-42`) to prevent cross-segment collisions.
   - Missing/blank invoice numbers (`None`) never match each other as duplicates.
3. **`LIKELY_DUPLICATE`** *(review warning -> `NEEDS_REVIEW`)*: Matching `vendor_normalized`, exact `invoice_date`, exact `Decimal` `total`, and normalized `currency` (skipped if any of date, total, or currency is missing).
4. **`POSSIBLE_DUPLICATE`** *(review warning -> `NEEDS_REVIEW`)*: Matching `invoice_number_normalized` with `difflib.SequenceMatcher` vendor similarity `> 0.85` (e.g. minor spelling or typo variations).

**Known duplicate limitations:**
- Different invoices with distinct invoice numbers, different dates/totals, or vendor similarity `<= 0.85` (e.g. a trading name completely different from the legal name) will not be linked automatically.
- Recording relies on previously reviewed invoices stored in the local `invoices.db`; unrecorded submissions or external ERP invoices are outside scope.

---

## 7. Security & Operational Limitations

Documented in detail in [docs/SECURITY_AUDIT.md](./SECURITY_AUDIT.md):

- **No authentication or authorization**: Endpoints (`/`, `/extract`, `/analyze`, `/records`) have no user accounts, session cookies, SSO, or role-based access control. Multi-user deployment requires council authentication/SSO in front of the app.
- **No rate limiting**: `/extract` and `/analyze` impose a `10 MB` size cap and binary magic-byte checks, but have no per-user or per-IP rate limiting against Gemini quota exhaustion.
- **Single-node SQLite concurrency & TTL**: `pending_analyses` rows enforce a single-use, 1-hour (`3600s`) binding verified atomically in SQLite `BEGIN IMMEDIATE`. Expired rows are pruned opportunistically on new `/analyze` calls rather than via a background cron job. SQLite is suited for single-node local evaluation, not multi-instance horizontal scaling.
- **HTTP security headers**: Local development responses do not inject CSP or `X-Frame-Options` headers (note: the UI preview relies on `blob:` URLs in `<iframe id="pdf-preview">` and `<img id="image-preview">`).
- **Environment-gated DB reset**: `POST /records/reset` returns HTTP `403` unless `APP_ENV` is `dev`, `development`, or `local`. Production configurations must never enable dev mode and should remove or isolate reset capabilities.
