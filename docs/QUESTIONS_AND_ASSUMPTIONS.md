# Questions and Assumptions — Council Invoice Checker

> **Transparency note:** No live interview was conducted with council accounts-payable staff. Every section below separates (1) facts explicitly given in *"The Invoice That Almost Got Paid"* assignment prompt, (2) questions whose real-world answers were not provided, and (3) the concrete design assumptions implemented in this prototype.

---

## 1. Which invoice formats and document quality are encountered?

- **Facts provided in the assignment:** Invoices arrive as supplier documents (PDFs and image scans/photos) with varied layouts and quality that must be triaged reliably before payment.
- **Answers not provided:** Actual supplier format distribution (searchable digital PDFs vs. flatbed scans vs. phone photos), multi-page frequency, compression/DPI standards, or non-standard attachments (XML/UBL/EDI e-invoices, CSV schedules, Word docs).
- **Assumption implemented:** Accepts **PDF, PNG, and JPEG** uploads up to **10 MB**, verified by binary magic-byte signatures (`%PDF-`, PNG, JPEG) and MIME consistency in `app/extractor.py` (`validate_upload`). Searchable multi-page digital PDFs use local `pypdf` text extraction (`pdf_text` route with explicit `=== PAGE N OF M ===` markers); scanned, hybrid, encrypted, sparse, or corrupted PDFs and PNG/JPEG files fall back automatically to Gemini multimodal vision (`pdf_vision` / `image_vision`).

---

## 2. Which invoice fields are mandatory?

- **Facts provided in the assignment:** Accounts-payable clerks need core identifying and financial fields extracted accurately and must see missing values clearly rather than having AI guess them.
- **Answers not provided:** Whether specific council cost-centre codes, purchase-order numbers, vendor bank/sort-code/IBAN details, VAT registration numbers, or service-period dates are mandatory rejection criteria.
- **Assumption implemented:**
  - `app/validator.py` treats **five fields as strictly mandatory** (`fail` → `DO_NOT_PAY_YET`): `vendor_name`, `invoice_number`, `invoice_date`, `currency`, and `total`.
  - Optional/advisory fields (`vendor_address`, `due_date`, `purchase_order`, `subtotal`, `tax`, `line_items`, `document_type`) are extracted and checked when present or flagged with warnings when incomplete (`NEEDS_REVIEW`).
  - Bank account / payment-instruction fields are intentionally not processed or stored in this triage prototype.

---

## 3. How should VAT, discounts, shipping and multiple tax rates be handled?

- **Facts provided in the assignment:** Arithmetic mismatches between line items, tax, and invoice totals are a primary source of erroneous payments and must be caught deterministically without relying on LLM math.
- **Answers not provided:** Whether council suppliers routinely include mixed VAT rates (20% standard, 5% reduced, 0% zero-rated, exempt), line-level vs. invoice-level discounts, delivery/carriage lines outside the main item table, CIS tax deductions, or specific rounding rules (per-line vs. invoice-level).
- **Assumption implemented:** Uses a deterministic **single-summary-total model** in `decimal.Decimal` (`float` rejected):
  - Checks `quantity × unit_price == line_item.amount` per line item.
  - Checks `sum(line_item.amount) == subtotal` when `line_items` and `subtotal` exist.
  - Checks `subtotal + tax == total` (or `sum(line_items) + tax == total` if `subtotal` is absent) within `MONEY_TOLERANCE = Decimal("0.01")`.
  - Invoices with standalone shipping charges, invoice-level discounts, or split tax tables not represented inside `line_items` fail reconciliation (`DO_NOT_PAY_YET`) so a clerk reviews them manually rather than auto-passing.

---

## 4. How should credit notes and foreign-currency invoices be reviewed?

- **Facts provided in the assignment:** Non-standard financial documents should surface clear human-review warnings rather than slipping through unexamined or silently converting currencies.
- **Answers not provided:** Approved council FX rate sources (invoice-date spot rate vs. monthly HMRC/ECB rate), how credit notes are paired to original debit invoices, and whether foreign-currency suppliers are permitted without treasury sign-off.
- **Assumption implemented:**
  - `EXPECTED_CURRENCY = "GBP"` in `app/validator.py`. Non-GBP invoices (such as `EUR` in `foreign_currency_07.pdf`) generate a warning (`NEEDS_REVIEW`) without performing any FX conversion; both printed `raw_text` (e.g., `1.234,56 €`) and normalized `Decimal` (`1234.56`) are preserved.
  - `document_type == "credit_note"` or any negative/zero total (`total <= 0`) triggers warnings (`NEEDS_REVIEW`); `document_type == "other"` fails validation (`DO_NOT_PAY_YET`).

---

## 5. What defines a duplicate invoice?

- **Facts provided in the assignment:** Preventing duplicate payments (including identical files re-uploaded or the same supplier invoice submitted in a different file/format) is central to the problem.
- **Answers not provided:** Whether credit notes or recurring fixed monthly retainers intentionally share invoice numbers/amounts/dates, how supplier parent/trading-name aliases map to ERP vendor IDs, and what lookback retention window applies.
- **Assumption implemented:** Checks SQLite history (`invoices` table) in strict priority order in `app/duplicates.py`:
  1. `EXACT_FILE` *(confirmed duplicate → `DO_NOT_PAY_YET`, recording blocked HTTP `409`)*: Matching backend-computed SHA-256 `file_hash`.
  2. `SAME_VENDOR_INVOICE` *(confirmed duplicate → `DO_NOT_PAY_YET`, recording blocked HTTP `409`)*: Matching `vendor_normalized` (lowercased, punctuation-stripped, legal suffixes like `ltd`/`limited`/`plc`/`inc` removed) and `invoice_number_normalized` (uppercased, separated `INV`/`INVOICE` prefix stripped while preserving words like `INVENTORY-0042`, leading zeros stripped per segment). Missing invoice numbers (`None`) never match each other.
  3. `LIKELY_DUPLICATE` *(review warning → `NEEDS_REVIEW`)*: Matching `vendor_normalized`, exact `invoice_date`, exact `Decimal` `total`, and `currency` (skipped if any field is missing).
  4. `POSSIBLE_DUPLICATE` *(review warning → `NEEDS_REVIEW`)*: Matching `invoice_number_normalized` with `difflib.SequenceMatcher` vendor similarity `> 0.85`.
  - Analyzing an invoice never inserts it into history automatically; only an explicit clerk click on **Record as reviewed** saves a record bound to a single-use `analysis_id`.

---

## 6. What existing payment or ERP system is used?

- **Facts provided in the assignment:** The tool assists accounts-payable staff reviewing invoices before payment—it must not autonomously pay or approve invoices.
- **Answers not provided:** Which finance/ERP system the council uses (e.g., SAP, Oracle Fusion, Agresso/Unit4, Civica Financials, TechOne), whether read-only PO/vendor master tables exist, or what webhook/export format is desired.
- **Assumption implemented:** Standalone FastAPI + SQLite prototype with **zero ERP/payment integration**. Verdicts (`SAFE_TO_REVIEW_QUICKLY`, `NEEDS_REVIEW`, `DO_NOT_PAY_YET`) are strictly advisory triage signals, and the UI reminds reviewers that no invoice is ever approved or paid automatically.

---

## 7. What authentication, access control and data retention are required?

- **Facts provided in the assignment:** A public live demo URL is part of the deliverable, built around synthetic invoices rather than real council supplier/bank data.
- **Answers not provided:** Council identity provider (Entra ID / OIDC / SAML), role model (clerk vs. supervisor override permissions), GDPR/financial retention period (typically 6–7 years), and audit export rules.
- **Assumption implemented:**
  - Strict **synthetic-demo-only** scope with an explicit warning banner in the UI.
  - Optional constant-time HTTP Basic Authentication (`DEMO_AUTH_REQUIRED`, `DEMO_ACCESS_USERNAME`, `DEMO_ACCESS_PASSWORD`) is implemented in `app/main.py`, **but the live Render Blueprint (`render.yaml`) sets `DEMO_AUTH_REQUIRED=false`** so evaluators can inspect the hosted demo without a password prompt. There is no user login, RBAC, or per-IP rate limiting on the live demo.
  - History reset (`POST /records/reset`) is blocked (`HTTP 403`) unless `APP_ENV` is explicitly a development value (`dev`/`development`/`local`), and it is not exposed in the UI.
  - Pending analysis tokens (`pending_analyses`) expire after 1 hour (`3600s`) and are single-use.

---

## 8. What is the expected invoice volume and response time?

- **Facts provided in the assignment:** Interactive browser review for single-invoice uploads demonstrating reliable error handling and clarity.
- **Answers not provided:** Daily/monthly invoice volume, peak batch sizes (e.g., 500 PDFs in a Monday morning queue), target P95 latency SLA, or acceptable external AI API spend per month.
- **Assumption implemented:** Synchronous single-document upload pipeline using `gemini-3.5-flash-lite` (`GEMINI_FALLBACK_MODEL=none`), local `pypdf` text extraction fast path for digital PDFs, `ThinkingConfig(thinking_level="LOW")`, `25s` extraction deadline, up to 2 SDK attempts for transient HTTP errors (`408`/`429`/`500`/`502`/`503`/`504`/`529`), and a `5s` `CLOSED -> OPEN -> HALF_OPEN` circuit-breaker cooldown (`time.monotonic()`). On Render Free (`DATABASE_PATH=/tmp/invoices.db`), cold starts after inactivity take roughly 30–60s and `/tmp/invoices.db` resets on instance spin-down or redeploy.
