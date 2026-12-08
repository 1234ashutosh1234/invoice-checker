# Security Audit & Reliability Hardening Report

**Scope**: Full repository inspection of `app/main.py`, `app/models.py`, `app/extractor.py`, `app/validator.py`, `app/duplicates.py`, `app/static/{index.html,app.js,style.css}`, `scripts/`, `tests/`, `requirements.txt`, and `.gitignore`.  
**Audit Date**: 2026-12-09  
**Post-Fix Verification**: `83 passed` in `pytest` (70 baseline + 13 security regression tests), `compileall`, `pip check`, `node --check`, and `git diff --check` all passed with exit code `0`.

---

## Executive Summary by Audit Area (A–J)

- **A. AI Output Validation**: `extract_invoice()` parses Gemini JSON via `json.loads(..., parse_float=Decimal)` and validates via `Invoice.model_validate()`. Two Medium issues were found and fixed: string `"null"` acceptance on `ExtractedField` and non-finite/overflowing `Decimal` inputs (`NaN`, `Infinity`, `1e9999999`).
- **B. Monetary Precision**: All monetary calculations in `app/models.py`, `app/extractor.py`, `app/validator.py`, `app/duplicates.py`, and `app/main.py` use `Decimal` (floats are explicitly rejected in `DecimalField._parse_decimal_strict`). The only `float` in the backend (`DuplicateMatch.similarity`) is a `SequenceMatcher` name-similarity score, never money.
- **C. Verdict Integrity**: Deterministic rules in `app/validator.py` and `app/main.py` guarantee `DO_NOT_PAY_YET` on any validation failure or confirmed duplicate (`EXACT_FILE` / `SAME_VENDOR_INVOICE`), `NEEDS_REVIEW` on any warning, `LIKELY_DUPLICATE`, `POSSIBLE_DUPLICATE`, or unresolved `review_flags`, and `SAFE_TO_REVIEW_QUICKLY` only when all checks pass cleanly. No code path approves or initiates payment.
- **D. File Upload Security**: Bounded reads (`MAX_FILE_SIZE_BYTES = 10 MB`), binary signature checks (`%PDF-`, PNG, JPEG), and MIME consistency checks are enforced. One Medium issue (unsanitized `file.filename` path traversal/control characters) was fixed.
- **E. Gemini & Prompt Injection**: System instructions are separated from inline `Part.from_bytes` document data and explicitly instruct Gemini to ignore embedded instructions. Verdict logic is strictly deterministic. One Medium issue (potential leakage of API keys or internal strings inside exception messages) was fixed.
- **F. API Key Protection**: `GEMINI_API_KEY` is read solely from `.env` / environment variables; `.gitignore` excludes `.env` and `*.db`; `git ls-files .env "*.db"` confirmed no secrets or databases exist in Git history; zero keys appear in `app/static/*`.
- **G. API & Database Security**: All SQL uses `?` parameters and closes connections in `finally`. `POST /records/reset` fails closed (`403`) unless `APP_ENV` is `dev`/`development`/`local`. One High TOCTOU concurrency race & missing DB uniqueness constraint was fixed.
- **H. Record Integrity**: `POST /records` previously trusted client-supplied `invoice_json` alongside the file without verifying that the JSON originated from that file. Server-side `pending_analyses` binding (`analysis_id` bound to `file_hash` and extracted `Invoice`) is now strictly enforced for every `POST /records` call with a 1-hour TTL, single-use `consumed_at` tracking, atomic `BEGIN IMMEDIATE` verification + recording, and no unanalyzed fallback.
- **I. Frontend Security**: `app/static/app.js` uses `textContent` and DOM element construction exclusively (zero `innerHTML`, zero `localStorage`/`sessionStorage`), revokes `URL.createObjectURL` handles on replace/reset/unload, and never exposes `/records/reset`.
- **J. Privacy & Deployment**: Invoice contents are not logged to stdout by the API server, a synthetic-demo-data warning is prominently displayed, and deployment limitations (no user auth, localhost HTTP, no rate limiting) are documented as Low-severity findings below.

---

## Detailed Findings

### High Severity

#### [H-1] Record Integrity: Client-Submitted `invoice_json` Not Bound to Analyzed Document
- **Severity**: High
- **Affected Files & Lines**:
  - `app/main.py` ([L149-L274](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/main.py#L149-L274))
  - `app/duplicates.py` ([L67-L74](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/duplicates.py#L67-L74), [L264-L336](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/duplicates.py#L264-L336))
  - `app/static/app.js` ([L634-L640](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/static/app.js#L634-L640))
- **Description**: `POST /records` accepted `file` + `invoice_json`. Server-side `validate_upload` and `validate_invoice` verified only that `file` was a valid PDF/image and that `invoice_json` was internally valid and consistent—they did **not** establish that `invoice_json` was actually extracted from `file`.
- **How It Could Be Exploited**: A client could upload Document A (`clean_01.pdf`) paired with fabricated, internally consistent `invoice_json` for Supplier B (`INV-999`), poisoning `invoices.db` with a false `(file_hash, vendor_normalized, invoice_number_normalized)` mapping. That would falsely block future uploads of Document A as `EXACT_FILE` duplicates and could distort `SAME_VENDOR_INVOICE` matching.
- **Recommended Fix**: Bind every `/analyze` result on the server (`analysis_id` -> `(file_hash, extracted_invoice_json)`) in SQLite, send `analysis_id` from the frontend when recording, verify `file_hash` and `invoice_json` match the server-stored analysis in `POST /records`, and require server-side verification (`analysis_id` or server re-extraction) for all production recording calls.
- **Actual Fix Applied**:
  - Added `pending_analyses` table (with `expires_at` and `consumed_at`), `PENDING_ANALYSIS_TTL_SECONDS = 3600`, `PendingAnalysisError`, `save_pending_analysis`, `get_pending_analysis`, and `consume_pending_and_record` in `app/duplicates.py`.
  - `POST /analyze` creates a server-issued `analysis_id` bound to the document's SHA-256 `file_hash` and extracted `Invoice` (without writing to `invoices` history).
  - Updated `app/static/app.js` to pass `analysis_id` in `POST /records`.
  - Updated `POST /records` in `app/main.py` to require `file`, `invoice_json`, and non-blank `analysis_id` on every request (removing the unanalyzed fallback completely) and call `consume_pending_and_record(...)`.
  - `consume_pending_and_record(...)` executes inside a SQLite `BEGIN IMMEDIATE` transaction, atomically verifying that `analysis_id` exists, has not been consumed (`409`), has not expired (`400`), matches the uploaded SHA-256 `file_hash` (`400`), and matches the `invoice_json` payload (`400`), then revalidates deterministically, enforces `EXACT_FILE`/`SAME_VENDOR_INVOICE` duplicate protection (`409`), inserts into `invoices`, and marks `consumed_at` so an `analysis_id` can never be reused even under concurrent requests.
  - **Regression Tests**: `test_records_requires_valid_unexpired_single_use_analysis_id`, `test_expired_pending_analysis_rejected`, and `test_concurrent_post_records_with_same_analysis_id_prevents_reuse` in [tests/test_security.py](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/tests/test_security.py#L169-L310).

#### [H-2] Concurrent Duplicate Insertion Race Condition (TOCTOU) & Missing DB Uniqueness Constraints
- **Severity**: High
- **Affected Files & Lines**:
  - `app/duplicates.py` ([L198-L246](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/duplicates.py#L198-L246), [L339-L433](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/duplicates.py#L339-L433))
  - `app/main.py` ([L292-L304](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/main.py#L292-L304))
- **Description**: Previously, `POST /records` ran `find_duplicates()` on one SQLite connection and then `record_invoice()` on a separate connection, with no uniqueness constraint in SQLite.
- **How It Could Be Exploited**: Two simultaneous `POST /records` requests (e.g., double-click or concurrent script) could both observe zero duplicates in `find_duplicates()` and both insert into `invoices`, bypassing confirmed-duplicate protection.
- **Recommended Fix**: Enforce partial unique indexes on `file_hash` and `(vendor_normalized, invoice_number_normalized)` in SQLite and perform the confirmed-duplicate check + `INSERT` inside a single `BEGIN IMMEDIATE` transaction.
- **Actual Fix Applied**: Added `idx_unique_file_hash` and `idx_unique_vendor_invoice` in `init_db()`, wrapped `record_invoice()` in `BEGIN IMMEDIATE` with atomic `EXACT_FILE` / `SAME_VENDOR_INVOICE` checks and `sqlite3.IntegrityError` handling raising `DuplicateRecordError` (mapped to HTTP `409 Conflict` in `POST /records`).
- **Regression Test**: `test_concurrent_record_invoice_prevents_duplicate_inserts` in [tests/test_security.py](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/tests/test_security.py#L222-L238).

---

### Medium Severity

#### [M-1] Non-Finite & Extreme `Decimal` Inputs (`NaN`, `Infinity`, `1e9999999`)
- **Severity**: Medium
- **Affected File & Lines**: `app/models.py` ([L107-L137](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/models.py#L107-L137))
- **Description**: `DecimalField._parse_decimal_strict` accepted `"NaN"`, `"Infinity"`, `"-Infinity"`, `"sNaN"`, and extreme exponents (`"1e9999999"`), and calling `abs()` on huge exponents raised `decimal.Overflow`.
- **How It Could Be Exploited**: Malformed model output or crafted `invoice_json` could bypass arithmetic checks (`NaN` comparisons evaluate `False`), cause `Overflow` / JSON serialization errors, or trigger excessive string conversion work.
- **Recommended Fix**: Reject non-finite `Decimal` values (`not parsed.is_finite()`) and enforce scale/magnitude bounds using `as_tuple().exponent` and `adjusted()` prior to any arithmetic.
- **Actual Fix Applied**: Added `parsed.is_finite()`, `abs(exponent) <= 12`, and `parsed.adjusted() <= 18` checks in `DecimalField._parse_decimal_strict`.
- **Regression Test**: `test_non_finite_and_extreme_decimals_rejected` in [tests/test_security.py](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/tests/test_security.py#L82-L88).

#### [M-2] String `"null"` Returned by AI Accepted as a Valid Field Value
- **Severity**: Medium
- **Affected File & Lines**: `app/models.py` ([L14-L21](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/models.py#L14-L21), [L59-L62](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/models.py#L59-L62), [L97-L122](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/models.py#L97-L122))
- **Description**: `ExtractedField[str]` previously accepted literal `"null"` (and whitespace-only strings) as populated values rather than `None`.
- **How It Could Be Exploited**: If Gemini emitted `"invoice_number": {"value": "null"}`, `validator.py` treated `"null"` as a valid invoice number and `duplicates.py` could match unrelated invoices sharing literal `"null"`.
- **Recommended Fix**: Normalize blank strings and literal `"null"` (case-insensitive) to `None` in `_normalize_optional_text` and `ExtractedField` / `DecimalField`.
- **Actual Fix Applied**: Updated `_normalize_optional_text` and added `@field_validator("value", mode="before")` on `ExtractedField` and `DecimalField`.
- **Regression Test**: `test_literal_null_strings_normalized_to_none` in [tests/test_security.py](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/tests/test_security.py#L94-L105).

#### [M-3] Unsanitized Exception Strings & Potential API Key Exposure in Error Responses
- **Severity**: Medium
- **Affected File & Lines**: `app/extractor.py` ([L111-L116](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/extractor.py#L111-L116), [L209-L216](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/extractor.py#L209-L216))
- **Description**: `extract_invoice()` previously forwarded raw `str(exc)` from `genai_errors.APIError` and unexpected `Exception` instances directly into HTTP `502` responses.
- **How It Could Be Exploited**: Transport, proxy, or SDK exceptions containing query parameters (`key=AIza...`), bearer tokens, or internal URLs/paths could leak secrets to browser clients.
- **Recommended Fix**: Redact API key / token patterns from `APIError` messages and return a generic error string for unexpected non-`APIError` exceptions.
- **Actual Fix Applied**: Added `_sanitize_error_message()` in `app/extractor.py` and replaced raw `exc` interpolation in generic `Exception` handling with `"Unexpected error calling Gemini API. Please try again."`.
- **Regression Test**: `test_gemini_error_redacts_api_keys_and_unexpected_internals` in [tests/test_security.py](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/tests/test_security.py#L111-L135).

#### [M-4] Unsanitized Upload Filenames Stored in SQLite and Returned in API Responses
- **Severity**: Medium
- **Affected File & Lines**: `app/main.py` ([L63-L73](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/main.py#L63-L73), [L151](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/main.py#L151), [L207](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/app/main.py#L207))
- **Description**: `file.filename` was stored directly in `invoices.filename` and echoed in JSON without stripping directory paths, URL-encoded traversal/control bytes (such as `%00`, `%0a`), or bounding length.
- **How It Could Be Exploited**: Clients could inject path-traversal strings (`../../etc/passwd`), null bytes, or oversized filenames into history records (and any downstream export/CSV/filesystem consumers).
- **Recommended Fix**: Percent-decode, extract basename across both POSIX and Windows separators, strip control characters, reject `.`/`..`, and cap at 255 characters.
- **Actual Fix Applied**: Added `_sanitize_filename()` in `app/main.py` and applied it in both `POST /analyze` and `POST /records`.
- **Regression Test**: `test_malicious_filenames_are_sanitized` in [tests/test_security.py](file:///C:/Users/mithu/.gemini/antigravity/scratch/invoice-checker/tests/test_security.py#L141-L162).

---

### Low Severity (Documented Only — Deferred)

1. **[L-1] Missing Authentication & Authorization** (`app/main.py`): Endpoints (`/extract`, `/analyze`, `/records`) have no user login or RBAC. Deferred by design for a local single-user take-home tool; production deployment requires council SSO/authentication.
2. **[L-2] Environment-Gated Database Reset** (`app/main.py:86-89`, `313-322`): `POST /records/reset` fails closed (`403`) unless `APP_ENV` is `dev`/`development`/`local`. Deferred; ensure production configs never set `APP_ENV` to a development value and consider removing the route in production builds.
3. **[L-3] Missing HTTP Security Headers** (`app/main.py`, `app/static/index.html`): Static and API responses do not set `X-Content-Type-Options: nosniff`, `X-Frame-Options`, or `Content-Security-Policy` (note: any CSP must permit `frame-src blob:` and `img-src blob:` for local preview). Deferred for local demo simplicity.
4. **[L-4] No Rate Limiting on External Gemini Endpoint** (`app/main.py:128-189`): `POST /extract` and `POST /analyze` have no per-client throttling, relying on the 10 MB upload cap. Deferred; add reverse-proxy rate limiting before multi-user exposure.
5. **[L-5] Magic-Byte Only File Inspection Without Deep PDF/Image Parsing** (`app/extractor.py:124-132`): `detect_file_signature` validates magic headers (`%PDF-`, PNG, JPEG) rather than decoding full PDF/image structures locally. Local parser RCE risk is avoided because files are not decoded on the server, though crafted header-valid files still reach Gemini.
6. **[L-6] Periodic Pruning of Idle `pending_analyses` Rows** (`app/duplicates.py`): `save_pending_analysis()` now sets `PENDING_ANALYSIS_TTL_SECONDS = 3600` and opportunistically prunes expired unconsumed/old rows on insert. A scheduled sweep would only be needed if a server stopped receiving `/analyze` calls after a burst.

---

## Verification Command Output

1. **`.\.venv\Scripts\python.exe -m compileall -q app scripts tests`**: Exit code `0`.
2. **`.\.venv\Scripts\python.exe -m pip check`**: `No broken requirements found.`
3. **`node --check app/static/app.js`**: `NODE_OK` (exit code `0`).
4. **`git diff --check`**: `GIT_DIFF_OK` (exit code `0`).
5. **`.\.venv\Scripts\python.exe -m pytest -v`** (offline/mocked, zero live Gemini calls): **`83 passed in 23.00s`** (70 baseline + 13 security regression tests in `tests/test_security.py`).
