from contextlib import asynccontextmanager
from decimal import Decimal
import json
import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError

from app.duplicates import (
    DEFAULT_DB_PATH,
    DuplicateMatch,
    InvoiceRecord,
    compute_file_hash,
    find_duplicates,
    init_db,
    list_records,
    record_invoice,
    reset_db,
)
from app.extractor import (
    MAX_FILE_SIZE_BYTES,
    ExtractorError,
    extract_invoice,
    validate_upload,
)
from app.models import HealthResponse, Invoice
from app.validator import ValidationCheck, Verdict, validate_invoice

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
STATIC_DIR = BASE_DIR / "static"

# Load environment variables (such as GEMINI_API_KEY) only from the project's .env file.
load_dotenv(dotenv_path=PROJECT_ROOT / ".env")


class AnalyzeResponse(BaseModel):
    """Combined extraction, deterministic validation, and duplicate detection output."""

    invoice: Invoice
    checks: list[ValidationCheck]
    duplicates: list[DuplicateMatch]
    verdict: Verdict
    reasons: list[str]
    file_hash: Optional[str] = None
    filename: Optional[str] = None


@asynccontextmanager
async def lifespan(fastapi_app: FastAPI):
    init_db(Path(getattr(fastapi_app.state, "db_path", DEFAULT_DB_PATH)))
    yield


app = FastAPI(
    title="City Council Invoice Checker",
    description="Extracts invoice fields and highlights what is safe to approve vs what needs a human look.",
    lifespan=lifespan,
)
app.state.db_path = DEFAULT_DB_PATH

# Serve plain HTML/CSS/JS frontend files from /static.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _get_db_path() -> Path:
    return Path(getattr(app.state, "db_path", DEFAULT_DB_PATH))


def _is_development_mode() -> bool:
    env = os.environ.get("APP_ENV", "").strip().lower()
    return env in {"dev", "development", "local"}


@app.get("/", include_in_schema=False)
def read_index() -> FileResponse:
    """Serve the single-page frontend."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Simple liveness endpoint to verify the server is running."""
    return HealthResponse(status="ok")


async def _read_bounded_upload(file: UploadFile) -> bytes:
    """Read an upload up to MAX_FILE_SIZE_BYTES + 1 bytes, failing fast if oversized."""
    file_bytes = await file.read(MAX_FILE_SIZE_BYTES + 1)
    if len(file_bytes) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Uploaded file exceeds the 10 MB maximum size limit.",
        )
    return file_bytes


@app.post("/extract", response_model=Invoice)
async def extract_invoice_endpoint(file: UploadFile = File(...)) -> Invoice:
    """Accept a PDF, PNG, or JPEG upload and return the raw extracted Invoice JSON."""
    file_bytes = await _read_bounded_upload(file)
    try:
        return await run_in_threadpool(
            extract_invoice,
            file_bytes,
            file.content_type or "",
        )
    except ExtractorError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@app.post("/analyze", response_model=AnalyzeResponse)
async def analyze_invoice_endpoint(file: UploadFile = File(...)) -> AnalyzeResponse:
    """Run extraction, deterministic validation, and SQLite duplicate detection."""
    file_bytes = await _read_bounded_upload(file)
    try:
        invoice = await run_in_threadpool(
            extract_invoice,
            file_bytes,
            file.content_type or "",
        )
    except ExtractorError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    file_hash = compute_file_hash(file_bytes)
    validation = validate_invoice(invoice)
    duplicates = find_duplicates(invoice, file_hash=file_hash, db_path=_get_db_path())

    confirmed_dup = any(
        d.match_type in ("EXACT_FILE", "SAME_VENDOR_INVOICE") for d in duplicates
    )
    possible_dup = any(
        d.match_type in ("LIKELY_DUPLICATE", "POSSIBLE_DUPLICATE") for d in duplicates
    )

    if validation.verdict == "DO_NOT_PAY_YET" or confirmed_dup:
        combined_verdict: Verdict = "DO_NOT_PAY_YET"
    elif validation.verdict == "NEEDS_REVIEW" or possible_dup or bool(invoice.review_flags):
        combined_verdict = "NEEDS_REVIEW"
    else:
        combined_verdict = "SAFE_TO_REVIEW_QUICKLY"

    # Surface duplicate reasons first since duplicate detection is highest priority.
    combined_reasons: list[str] = []
    seen: set[str] = set()
    for msg in [d.message for d in duplicates] + validation.reasons:
        if msg not in seen:
            seen.add(msg)
            combined_reasons.append(msg)

    return AnalyzeResponse(
        invoice=invoice,
        checks=validation.checks,
        duplicates=duplicates,
        verdict=combined_verdict,
        reasons=combined_reasons,
        file_hash=file_hash,
        filename=file.filename,
    )


@app.post("/records", response_model=InvoiceRecord, status_code=201)
async def create_record_endpoint(
    file: UploadFile = File(...),
    invoice_json: str = Form(...),
) -> InvoiceRecord:
    """Explicitly record a reviewed invoice after validating the file and revalidating fields."""
    file_bytes = await _read_bounded_upload(file)
    try:
        validate_upload(file_bytes, file.content_type or "")
    except ExtractorError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    # Always compute SHA-256 on the backend from uploaded bytes; never trust client hashes.
    file_hash = compute_file_hash(file_bytes)

    try:
        raw_payload = json.loads(invoice_json, parse_float=Decimal)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid invoice_json payload: {exc}",
        ) from exc

    try:
        invoice = Invoice.model_validate(raw_payload)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Invoice schema validation failed: {exc}",
        ) from exc

    # Deterministically revalidate the invoice before saving it to history.
    validation = validate_invoice(invoice)
    if validation.verdict == "DO_NOT_PAY_YET":
        raise HTTPException(
            status_code=400,
            detail=(
                "Cannot record invoice that failed validation (DO_NOT_PAY_YET): "
                + "; ".join(validation.reasons)
            ),
        )

    # Prevent repeated requests from creating duplicate confirmed history records.
    duplicates = find_duplicates(invoice, file_hash=file_hash, db_path=_get_db_path())
    confirmed_duplicates = [
        d for d in duplicates if d.match_type in ("EXACT_FILE", "SAME_VENDOR_INVOICE")
    ]
    if confirmed_duplicates:
        first_match = confirmed_duplicates[0]
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot record confirmed duplicate ({first_match.match_type}): "
                f"{first_match.message}"
            ),
        )

    record_status = (
        "REVIEWED"
        if validation.verdict == "SAFE_TO_REVIEW_QUICKLY"
        else "REVIEWED_WITH_WARNINGS"
    )

    return record_invoice(
        invoice=invoice,
        file_hash=file_hash,
        filename=file.filename,
        status=record_status,
        db_path=_get_db_path(),
    )


@app.get("/records", response_model=list[InvoiceRecord])
def get_records_endpoint() -> list[InvoiceRecord]:
    """Return all recorded invoice history entries."""
    return list_records(db_path=_get_db_path())


@app.post("/records/reset")
def reset_records_endpoint() -> dict:
    """Clear invoice history; restricted strictly to development mode."""
    if not _is_development_mode():
        raise HTTPException(
            status_code=403,
            detail="Database reset is only available when APP_ENV=development.",
        )
    deleted_count = reset_db(db_path=_get_db_path())
    return {"status": "reset", "deleted_count": deleted_count}
