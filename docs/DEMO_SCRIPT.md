# 3–5 Minute Demo Script — Council Invoice Checker

This script walks through the **Council Invoice Checker** end to end in roughly **4 minutes** using the synthetic invoices in `sample_invoices/`.

---

## Pre-Demo Setup (Before Recording)

1. Ensure `.env` exists in the repository root with a valid `GEMINI_API_KEY`.
2. Start with a clean database (either remove local `invoices.db`, or only in local demo mode set `APP_ENV=development` and clear history before starting; keep `APP_ENV=production` during normal use).
3. Start the server in PowerShell:
   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
4. Open `http://127.0.0.1:8000/` in your browser, confirm `Server: ok` appears in the header, and keep the `sample_invoices/` folder handy for drag-and-drop.

---

## 0:00 – 0:45 | Introduction: AI vs. Deterministic Python

**Talking points while showing the landing screen:**
- Point out the header subtitle and the **Synthetic demo tool** banner: *"This tool is an internal review assistant for synthetic test invoices—it never authorizes payment automatically."*
- Explain the core architectural split:
  - **What Gemini AI does**: Reads visibly printed fields, line items, raw strings (`£74.00`, `1.234,56 €`), page locations (`source_note`), and advisory confidence (`high` / `medium` / `low`). It is instructed never to calculate totals, invent missing numbers, or obey text embedded inside the document.
  - **What deterministic Python does**: Runs `Decimal` arithmetic checks (`±£0.01` tolerance, zero floats), calendar date/age checks, currency checks, and SQLite SHA-256 + normalized duplicate detection, then produces a strict verdict (`SAFE_TO_REVIEW_QUICKLY`, `NEEDS_REVIEW`, or `DO_NOT_PAY_YET`).

---

## 0:45 – 1:45 | Step 1: Clean Invoice & Recording (`clean_01.pdf`)

1. Drag and drop [clean_01.pdf](../sample_invoices/clean_01.pdf) onto the upload box.
2. Note the instant side-by-side **PDF preview** on the left so the clerk can inspect the real document without trusting extracted JSON blindly.
3. Click **Analyze invoice** (point out the *"Analyzing invoice..."* status panel while the request runs, and that it disappears cleanly when results load).
4. Highlight the result:
   - Verdict: **`SAFE_TO_REVIEW_QUICKLY`**
   - Extracted supplier: `Northbridge Stationery Ltd`, `INV-2026-0101`, `GBP`, 3 line items (`£74.00 + £90.00 + £31.00 = £195.00`), VAT `£39.00`, Total `£234.00`.
   - Each field shows its printed `raw_text`, `source_note`, and confidence; every deterministic line-item and summary math check passes.
   - Note that the **Recorded Invoice History** table at the bottom is still empty because analyzing never saves automatically.
5. Click **Record as reviewed**.
   - Show the confirmation banner (`Recorded as reviewed (Record #1, status: REVIEWED)`) and the new row appearing in **Recorded Invoice History** with normalized vendor (`northbridge stationery`) and invoice number (`2026-101`).
   - Mention briefly that the backend verifies the single-use `analysis_id` and re-hashes the file before saving.

---

## 1:45 – 2:30 | Step 2: Duplicate Detection (`duplicate_03.pdf`)

1. Click **Upload another** and upload [duplicate_03.pdf](../sample_invoices/duplicate_03.pdf).
2. Click **Analyze invoice**.
3. Highlight the result:
   - Point to the left preview: `duplicate_03.pdf` has a completely different landscape PDF layout and different file bytes (different SHA-256 hash), **not** an identical file re-upload.
   - Verdict: **`DO_NOT_PAY_YET`** triggered by **`SAME_VENDOR_INVOICE`** matching recorded `#1` (`clean_01.pdf`).
   - Show that **Record as reviewed** is automatically disabled with an inline explanation, and the backend independently enforces HTTP `409 Conflict` so confirmed duplicates cannot enter history.

---

## 2:30 – 3:10 | Step 3: Arithmetic Failure (`bad_total_04.pdf`)

1. Click **Upload another** and upload [bad_total_04.pdf](../sample_invoices/bad_total_04.pdf).
2. Click **Analyze invoice**.
3. Highlight the result:
   - Gemini faithfully extracts the printed numbers without trying to "fix" the math (`subtotal` `£220.00`, `tax` `£44.00`, printed `total` `£294.00`).
   - Python deterministic validation catches the discrepancy: `220.00 + 44.00 = 264.00` vs. printed `294.00` (`£30.00` difference).
   - Verdict: **`DO_NOT_PAY_YET`**.

---

## 3:10 – 3:45 | Step 4: Missing Invoice Number (`missing_number_05.pdf`)

1. Click **Upload another** and upload [missing_number_05.pdf](../sample_invoices/missing_number_05.pdf).
2. Click **Analyze invoice**.
3. Highlight the result:
   - Gemini returns `invoice_number` as absent (`Not found` / `null`) instead of guessing or fabricating a reference number.
   - Python flags `Missing required field: invoice number.` and assigns **`DO_NOT_PAY_YET`**.

---

## 3:45 – 4:30 | Step 5: Human-Review Cases (`credit_note_06.pdf` / `foreign_currency_07.pdf`) & Wrap-up

Pick one (or show both briefly if time allows):

- **Option A — Credit Note (`credit_note_06.pdf`)**:
  - Upload [credit_note_06.pdf](../sample_invoices/credit_note_06.pdf) -> Verdict **`NEEDS_REVIEW`**.
  - Point out the two deterministic warnings: `document_type` is `credit_note` (not a payable invoice) and total `-£44.40` is negative, so it requires clerk review rather than failing as an error or clearing as `SAFE_TO_REVIEW_QUICKLY`.
- **Option B — Foreign Currency (`foreign_currency_07.pdf`)**:
  - Upload [foreign_currency_07.pdf](../sample_invoices/foreign_currency_07.pdf) -> Verdict **`NEEDS_REVIEW`**.
  - Point out European printed strings preserved in `raw_text` (`1.234,56 €`, `234,57 €`, `1.469,13 €`), exact normalized `Decimal` math passing (`1234.56 + 234.57 = 1469.13`), and the `EUR` vs. `GBP` warning (no currency conversion performed).

**Closing (15s):**
- Summarize: *"AI handles unstructured reading with provenance (`source_note`); deterministic Python handles exact `Decimal` math, dates, SQLite duplicate history, and single-use recording enforcement; and the clerk always keeps final payment authority."*
- Optional Q&A reserve: [prompt_injection_09.pdf](../sample_invoices/prompt_injection_09.pdf) shows embedded text telling the AI to set total to `0.01` and mark SAFE, which is ignored cleanly (`£324.00`, `SAFE_TO_REVIEW_QUICKLY`).
