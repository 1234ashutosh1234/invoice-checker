import base64
from contextlib import asynccontextmanager
from decimal import Decimal
import json
import logging
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
import time
from typing import Optional
from urllib.parse import unquote

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError

from app.duplicates import (
    DEFAULT_DB_PATH,
    DuplicateMatch,
    DuplicateRecordError,
    InvoiceRecord,
    PendingAnalysisError,
    compute_file_hash,
    consume_pending_and_record,
    find_duplicates,
    init_db,
    list_records,
    reset_db,
    resolve_db_path,
    save_pending_analysis,
)
from app.extractor import (
    MAX_FILE_SIZE_BYTES,
    ExtractionMetrics,
    ExtractorError,
    clear_last_extraction_metrics,
    close_gemini_client,
    extract_invoice,
    get_last_extraction_metrics,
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

    analysis_id: Optional[str] = None
    invoice: Invoice
    checks: list[ValidationCheck]
    duplicates: list[DuplicateMatch]
    verdict: Verdict
    reasons: list[str]
    file_hash: Optional[str] = None
    filename: Optional[str] = None


def _sanitize_filename(filename: Optional[str]) -> Optional[str]:
    """Strip directory traversal components, control characters, and excessive length."""
    if not filename:
        return None
    # Decode URL-encoded multipart characters (e.g. %00, %2f) before stripping paths.
    decoded = unquote(filename)
    base = PureWindowsPath(PurePosixPath(decoded).name).name
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", base).strip()
    if not cleaned or cleaned in {".", ".."}:
        return None
    return cleaned[:255]


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(fastapi_app: FastAPI):
    override = getattr(fastapi_app.state, "db_path", None)
    db_path = Path(override) if override is not None else resolve_db_path()
    init_db(db_path)
    try:
        yield
    finally:
        close_gemini_client()


app = FastAPI(
    title="City Council Invoice Checker",
    description="Extracts invoice fields and highlights what is safe to approve vs what needs a human look.",
    lifespan=lifespan,
)
app.state.db_path = None

# Serve plain HTML/CSS/JS frontend files from /static.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _get_db_path() -> Path:
    override = getattr(app.state, "db_path", None)
    if override is not None:
        return Path(override)
    return resolve_db_path()


def _is_development_mode() -> bool:
    env = os.environ.get("APP_ENV", "").strip().lower()
    return env in {"dev", "development", "local"}


def _is_demo_auth_required() -> bool:
    raw = os.environ.get("DEMO_AUTH_REQUIRED", "").strip().lower()
    if raw in {"", "0", "false", "no", "off"}:
        return False
    return True


def _unauthorized_response() -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"detail": "Authentication required."},
        headers={"WWW-Authenticate": 'Basic realm="Council Invoice Checker", charset="UTF-8"'},
    )


@app.middleware("http")
async def demo_basic_auth_middleware(request: Request, call_next):
    """Protect all routes except /health with optional constant-time HTTP Basic Auth."""
    if not _is_demo_auth_required():
        return await call_next(request)

    if request.url.path == "/health" and request.method in {"GET", "HEAD"}:
        return await call_next(request)

    expected_user = os.environ.get("DEMO_ACCESS_USERNAME", "")
    expected_pass = os.environ.get("DEMO_ACCESS_PASSWORD", "")
    if not expected_user.strip() or not expected_pass:
        # Fail closed if auth is enabled without server credentials configured.
        return JSONResponse(
            status_code=503,
            content={"detail": "Authentication is enabled but demo credentials are not configured."},
        )

    auth_header = request.headers.get("Authorization", "")
    scheme, _, param = auth_header.partition(" ")
    if scheme.lower() != "basic" or not param.strip():
        return _unauthorized_response()

    try:
        decoded = base64.b64decode(param.strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return _unauthorized_response()

    provided_user, sep, provided_pass = decoded.partition(":")
    if not sep or not provided_user or not provided_pass:
        return _unauthorized_response()

    user_ok = secrets.compare_digest(
        provided_user.encode("utf-8"), expected_user.encode("utf-8")
    )
    pass_ok = secrets.compare_digest(
        provided_pass.encode("utf-8"), expected_pass.encode("utf-8")
    )
    if not (user_ok and pass_ok):
        return _unauthorized_response()

    return await call_next(request)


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
        headers = (
            {"Retry-After": str(exc.retry_after_seconds)}
            if getattr(exc, "retry_after_seconds", None) is not None
            else None
        )
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message,
            headers=headers,
        ) from exc


def _run_extract_in_worker(
    file_bytes: bytes, mime_type: str
) -> tuple[Invoice, Optional[ExtractionMetrics]]:
    clear_last_extraction_metrics()
    invoice = extract_invoice(file_bytes, mime_type)
    return invoice, get_last_extraction_metrics()


@app.post("/analyze", response_model=AnalyzeResponse)
async def analyze_invoice_endpoint(file: UploadFile = File(...)) -> AnalyzeResponse:
    """Run extraction, deterministic validation, and SQLite duplicate detection."""
    analysis_start = time.perf_counter()

    prep_start = time.perf_counter()
    file_bytes = await _read_bounded_upload(file)
    file_hash = compute_file_hash(file_bytes)
    safe_filename = _sanitize_filename(file.filename)
    file_prep_ms = (time.perf_counter() - prep_start) * 1000.0

    extract_start = time.perf_counter()
    try:
        invoice, metrics = await run_in_threadpool(
            _run_extract_in_worker,
            file_bytes,
            file.content_type or "",
        )
    except ExtractorError as exc:
        headers = (
            {"Retry-After": str(exc.retry_after_seconds)}
            if getattr(exc, "retry_after_seconds", None) is not None
            else None
        )
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message,
            headers=headers,
        ) from exc
    extract_wall_ms = (time.perf_counter() - extract_start) * 1000.0

    db_path = _get_db_path()

    validation_start = time.perf_counter()
    validation = validate_invoice(invoice)
    validation_ms = (time.perf_counter() - validation_start) * 1000.0

    duplicates_start = time.perf_counter()
    duplicates = find_duplicates(invoice, file_hash=file_hash, db_path=db_path)
    duplicates_ms = (time.perf_counter() - duplicates_start) * 1000.0

    analysis_id = save_pending_analysis(invoice, file_hash=file_hash, db_path=db_path)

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

    total_ms = (time.perf_counter() - analysis_start) * 1000.0
    pdf_text_ms = metrics.pdf_text_ms if metrics is not None else 0.0
    gemini_ms = metrics.gemini_ms if metrics is not None else extract_wall_ms
    route = metrics.route if metrics is not None else "unknown"
    page_count = metrics.page_count if metrics is not None else None
    verified_mime = metrics.mime_type if metrics is not None else (file.content_type or "")
    model_used = metrics.model_used if metrics is not None else "mocked"
    used_fallback = metrics.used_fallback if metrics is not None else False

    logger.info(
        "Analysis timing: model=%s fallback=%s route=%s mime=%s size_bytes=%d pages=%s file_prep_ms=%.1f "
        "pdf_text_ms=%.1f gemini_ms=%.1f validation_ms=%.1f duplicate_ms=%.1f total_ms=%.1f",
        model_used,
        used_fallback,
        route,
        verified_mime,
        len(file_bytes),
        page_count,
        file_prep_ms,
        pdf_text_ms,
        gemini_ms,
        validation_ms,
        duplicates_ms,
        total_ms,
    )

    return AnalyzeResponse(
        analysis_id=analysis_id,
        invoice=invoice,
        checks=validation.checks,
        duplicates=duplicates,
        verdict=combined_verdict,
        reasons=combined_reasons,
        file_hash=file_hash,
        filename=safe_filename,
    )


@app.post("/records", response_model=InvoiceRecord, status_code=201)
async def create_record_endpoint(
    file: UploadFile = File(...),
    invoice_json: str = Form(...),
    analysis_id: str = Form(...),
) -> InvoiceRecord:
    """Explicitly record a reviewed invoice bound to a single-use, unexpired analysis_id."""
    cleaned_analysis_id = analysis_id.strip()
    if not cleaned_analysis_id:
        raise HTTPException(
            status_code=400,
            detail="analysis_id must not be blank.",
        )

    file_bytes = await _read_bounded_upload(file)
    try:
        validate_upload(file_bytes, file.content_type or "")
    except ExtractorError as exc:
        headers = (
            {"Retry-After": str(exc.retry_after_seconds)}
            if getattr(exc, "retry_after_seconds", None) is not None
            else None
        )
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message,
            headers=headers,
        ) from exc

    # Always compute SHA-256 on the backend from uploaded bytes; never trust client hashes.
    file_hash = compute_file_hash(file_bytes)
    safe_filename = _sanitize_filename(file.filename)
    db_path = _get_db_path()

    try:
        raw_payload = json.loads(invoice_json, parse_float=Decimal)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid invoice_json payload: {exc}",
        ) from exc

    try:
        client_invoice = Invoice.model_validate(raw_payload)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Invoice schema validation failed: {exc}",
        ) from exc

    try:
        return consume_pending_and_record(
            analysis_id=cleaned_analysis_id,
            file_hash=file_hash,
            client_invoice=client_invoice,
            filename=safe_filename,
            db_path=db_path,
        )
    except PendingAnalysisError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    except DuplicateRecordError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot record confirmed duplicate ({exc.match_type}): {exc.message}",
        ) from exc


@app.get("/records", response_model=list[InvoiceRecord])
def get_records_endpoint(response: Response) -> list[InvoiceRecord]:
    """Return all recorded invoice history entries without HTTP caching."""
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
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
