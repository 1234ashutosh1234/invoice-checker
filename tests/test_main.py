"""Endpoint tests for app/main.py using FastAPI TestClient."""

from fastapi.testclient import TestClient
import pytest

from app.extractor import (
    MAX_FILE_SIZE_BYTES,
    ExtractionAPIError,
    ExtractorConfigError,
    InvalidExtractionResponseError,
)
from app.main import app
from app.models import Invoice

client = TestClient(app)

VALID_PDF_BYTES = b"%PDF-1.7\n%endpoint-test"
PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def test_health_endpoint() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_post_extract_success_with_mocked_extractor(monkeypatch: pytest.MonkeyPatch) -> None:
    sample_invoice = Invoice.model_validate(
        {
            "vendor_name": {
                "value": "Civic Supplies Co",
                "source_note": "top-left header",
                "confidence": "high",
            },
            "invoice_number": {
                "value": "CS-1001",
                "source_note": "top-right header",
                "confidence": "high",
            },
            "due_date": None,
            "total": {
                "value": "120.00",
                "raw_text": "$120.00",
                "source_note": "bottom right",
                "confidence": "high",
            },
            "document_type": {
                "value": "invoice",
                "source_note": "title",
                "confidence": "high",
            },
        }
    )

    recorded_args: list[tuple[bytes, str]] = []

    def fake_extract(file_bytes: bytes, mime_type: str) -> Invoice:
        recorded_args.append((file_bytes, mime_type))
        return sample_invoice

    monkeypatch.setattr("app.main.extract_invoice", fake_extract)

    response = client.post(
        "/extract",
        files={"file": ("invoice.pdf", VALID_PDF_BYTES, "application/pdf")},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["vendor_name"]["value"] == "Civic Supplies Co"
    assert body["due_date"] == {"value": None, "source_note": None, "confidence": None}
    assert body["total"] == {
        "value": "120.00",
        "source_note": "bottom right",
        "confidence": "high",
        "raw_text": "$120.00",
    }
    assert recorded_args == [(VALID_PDF_BYTES, "application/pdf")]


def test_post_extract_empty_file_returns_400() -> None:
    response = client.post(
        "/extract",
        files={"file": ("empty.pdf", b"", "application/pdf")},
    )
    assert response.status_code == 400
    assert "empty" in response.json()["detail"].lower()


def test_post_extract_unsupported_and_mismatched_files_return_415() -> None:
    spoofed = client.post(
        "/extract",
        files={"file": ("fake.pdf", b"not a real pdf", "application/pdf")},
    )
    assert spoofed.status_code == 415

    mismatched = client.post(
        "/extract",
        files={"file": ("photo.jpg", PNG_BYTES, "image/jpeg")},
    )
    assert mismatched.status_code == 415


def test_post_extract_oversized_file_returns_413(monkeypatch: pytest.MonkeyPatch) -> None:
    def should_not_be_called(_file_bytes: bytes, _mime_type: str) -> Invoice:
        raise AssertionError("extract_invoice should not run for oversized files")

    monkeypatch.setattr("app.main.extract_invoice", should_not_be_called)

    oversized = VALID_PDF_BYTES + b"x" * (MAX_FILE_SIZE_BYTES + 1 - len(VALID_PDF_BYTES))
    response = client.post(
        "/extract",
        files={"file": ("huge.pdf", oversized, "application/pdf")},
    )
    assert response.status_code == 413
    assert "10 mb" in response.json()["detail"].lower()


@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (ExtractorConfigError("GEMINI_API_KEY missing"), 503),
        (ExtractionAPIError("Gemini API failure"), 502),
        (InvalidExtractionResponseError("Malformed JSON"), 502),
    ],
)
def test_post_extract_maps_extractor_errors_to_http_status(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected_status: int,
) -> None:
    def raise_error(_file_bytes: bytes, _mime_type: str) -> Invoice:
        raise error

    monkeypatch.setattr("app.main.extract_invoice", raise_error)

    response = client.post(
        "/extract",
        files={"file": ("invoice.pdf", VALID_PDF_BYTES, "application/pdf")},
    )
    assert response.status_code == expected_status
    assert response.json()["detail"] == str(error)
