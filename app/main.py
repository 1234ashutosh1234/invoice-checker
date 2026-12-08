from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.extractor import (
    MAX_FILE_SIZE_BYTES,
    ExtractorError,
    extract_invoice,
)
from app.models import HealthResponse, Invoice

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
STATIC_DIR = BASE_DIR / "static"

# Load environment variables (such as GEMINI_API_KEY) only from the project's .env file.
load_dotenv(dotenv_path=PROJECT_ROOT / ".env")

app = FastAPI(
    title="City Council Invoice Checker",
    description="Extracts invoice fields and highlights what is safe to approve vs what needs a human look.",
)

# Serve plain HTML/CSS/JS frontend files from /static.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def read_index() -> FileResponse:
    """Serve the single-page frontend."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Simple liveness endpoint to verify the server is running."""
    return HealthResponse(status="ok")


@app.post("/extract", response_model=Invoice)
async def extract_invoice_endpoint(file: UploadFile = File(...)) -> Invoice:
    """Accept a PDF, PNG, or JPEG upload and return the raw extracted Invoice JSON."""
    # Read at most MAX_FILE_SIZE_BYTES + 1 bytes so oversized uploads fail fast.
    file_bytes = await file.read(MAX_FILE_SIZE_BYTES + 1)
    if len(file_bytes) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Uploaded file exceeds the 10 MB maximum size limit.",
        )

    try:
        return await run_in_threadpool(
            extract_invoice,
            file_bytes,
            file.content_type or "",
        )
    except ExtractorError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
