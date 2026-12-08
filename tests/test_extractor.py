"""Unit tests for Gemini invoice extraction using mocked clients."""

from decimal import Decimal
import json
from types import SimpleNamespace

from google.genai import errors as genai_errors
import pytest

from app.extractor import (
    EXTRACTION_SYSTEM_PROMPT,
    ExtractionAPIError,
    ExtractorConfigError,
    InvalidExtractionResponseError,
    extract_invoice,
)
from app.models import Invoice

VALID_PDF_BYTES = b"%PDF-1.7\n%mock-invoice"


class FakeModels:
    """Fake google-genai models namespace recording the latest request."""

    def __init__(self, response_text: str | None = None, error: Exception | None = None) -> None:
        self.response_text = response_text
        self.error = error
        self.calls: list[dict] = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(text=self.response_text)


class FakeClient:
    """Fake google-genai Client stub."""

    def __init__(self, response_text: str | None = None, error: Exception | None = None) -> None:
        self.models = FakeModels(response_text=response_text, error=error)


def test_successful_structured_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "vendor_name": {
            "value": "Northside Civil Works Ltd",
            "source_note": "top-left letterhead",
            "confidence": "high",
        },
        "vendor_address": {
            "value": "42 Quarry Road, Bristol",
            "source_note": "under vendor name",
            "confidence": "high",
        },
        "invoice_number": {
            "value": "INV-2026-0412",
            "source_note": "top-right header",
            "confidence": "high",
        },
        "invoice_date": {
            "value": "2026-11-15",
            "source_note": "top-right header",
            "confidence": "high",
        },
        "due_date": {
            "value": None,
            "source_note": "not found",
            "confidence": "low",
        },
        "currency": {
            "value": "GBP",
            "source_note": "totals label",
            "confidence": "medium",
        },
        "purchase_order": {
            "value": "PO-8812",
            "source_note": "reference row",
            "confidence": "high",
        },
        "line_items": [
            {
                "description": {
                    "value": "Road resurfacing patch",
                    "source_note": "line items row 1",
                    "confidence": "high",
                },
                "quantity": {
                    "value": "2.5",
                    "source_note": "line items row 1 qty",
                    "confidence": "high",
                },
                "unit_price": {
                    "value": "400.00",
                    "raw_text": "£400.00",
                    "source_note": "line items row 1 unit price",
                    "confidence": "high",
                },
                "amount": {
                    "value": "1000.00",
                    "raw_text": "£1,000.00",
                    "source_note": "line items row 1 amount",
                    "confidence": "high",
                },
            }
        ],
        "subtotal": {
            "value": "1000.00",
            "raw_text": "£1,000.00",
            "source_note": "totals summary",
            "confidence": "high",
        },
        "tax": {
            "value": 200.00,
            "raw_text": "£200.00",
            "source_note": "totals summary",
            "confidence": "high",
        },
        "total": {
            "value": "1200.00",
            "raw_text": "£1,200.00",
            "source_note": "totals summary",
            "confidence": "high",
        },
        "document_type": {
            "value": "invoice",
            "source_note": "document title",
            "confidence": "high",
        },
    }

    fake_client = FakeClient(response_text=json.dumps(payload))
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")

    invoice = extract_invoice(VALID_PDF_BYTES, "application/pdf", client=fake_client)

    assert isinstance(invoice, Invoice)
    assert invoice.vendor_name.value == "Northside Civil Works Ltd"
    assert invoice.due_date.value is None
    assert invoice.line_items is not None
    assert invoice.line_items[0].quantity.value == Decimal("2.5")
    assert invoice.line_items[0].amount.raw_text == "£1,000.00"
    assert invoice.tax.value == Decimal("200.0")
    assert isinstance(invoice.tax.value, Decimal)
    assert invoice.total.value == Decimal("1200.00")
    assert invoice.document_type.value == "invoice"

    assert len(fake_client.models.calls) == 1
    call = fake_client.models.calls[0]
    assert call["model"] == "gemini-2.5-flash"
    assert call["config"].system_instruction == EXTRACTION_SYSTEM_PROMPT
    assert call["config"].response_mime_type == "application/json"
    assert call["config"].response_schema is Invoice
    assert call["config"].temperature == 0.0


def test_missing_api_key_raises_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ExtractorConfigError) as exc_info:
        extract_invoice(VALID_PDF_BYTES, "application/pdf")
    assert exc_info.value.status_code == 503

    monkeypatch.setenv("GEMINI_API_KEY", "   ")
    with pytest.raises(ExtractorConfigError) as exc_info:
        extract_invoice(VALID_PDF_BYTES, "application/pdf")
    assert exc_info.value.status_code == 503


def test_invalid_or_empty_json_raises_response_error() -> None:
    bad_json_client = FakeClient(response_text="{not-valid-json")
    with pytest.raises(InvalidExtractionResponseError) as exc_info:
        extract_invoice(VALID_PDF_BYTES, "application/pdf", client=bad_json_client)
    assert exc_info.value.status_code == 502

    empty_client = FakeClient(response_text="   ")
    with pytest.raises(InvalidExtractionResponseError) as exc_info:
        extract_invoice(VALID_PDF_BYTES, "application/pdf", client=empty_client)
    assert exc_info.value.status_code == 502


def test_gemini_api_failure_raises_extraction_api_error() -> None:
    api_err = genai_errors.APIError(503, {"error": {"message": "Service unavailable"}})
    failing_client = FakeClient(error=api_err)
    with pytest.raises(ExtractionAPIError) as exc_info:
        extract_invoice(VALID_PDF_BYTES, "application/pdf", client=failing_client)
    assert exc_info.value.status_code == 502

    unexpected_client = FakeClient(error=RuntimeError("network timeout"))
    with pytest.raises(ExtractionAPIError) as exc_info:
        extract_invoice(VALID_PDF_BYTES, "application/pdf", client=unexpected_client)
    assert exc_info.value.status_code == 502


def test_invalid_model_response_schema_raises_response_error() -> None:
    invalid_schema_payload = json.dumps(
        {
            "document_type": {"value": "purchase_order", "confidence": "high"},
            "total": {"value": "not-a-decimal"},
        }
    )
    client = FakeClient(response_text=invalid_schema_payload)
    with pytest.raises(InvalidExtractionResponseError) as exc_info:
        extract_invoice(VALID_PDF_BYTES, "application/pdf", client=client)
    assert exc_info.value.status_code == 502


def test_regression_missing_monetary_metadata_and_malformed_raw_text() -> None:
    payload = {
        "vendor_name": {
            "value": "ABC Office Supplies Ltd",
            "source_note": "top-left header",
            "confidence": "high",
        },
        "line_items": [
            {
                "description": {
                    "value": "Office paper",
                    "source_note": "line items row 1",
                    "confidence": "high",
                },
                "quantity": {
                    "value": "2",
                    "source_note": "line items row 1",
                    "confidence": "high",
                },
                "unit_price": {
                    "value": "25.00",
                    "raw_text": "£25.00”, ",
                    "source_note": "line items row 1, Unit Price",
                    "confidence": "high",
                },
                "amount": {
                    "value": "50.00",
                    "raw_text": "£50.00",
                    "source_note": None,
                    "confidence": None,
                },
            }
        ],
        "subtotal": {
            "value": "80.00",
            "raw_text": "£80.00",
            "source_note": None,
            "confidence": None,
        },
        "tax": {
            "value": "16.00",
            "raw_text": "£16.00",
            "source_note": None,
            "confidence": None,
        },
        "total": {
            "value": "96.00",
            "raw_text": "£96.00",
            "source_note": None,
            "confidence": None,
        },
    }

    client = FakeClient(response_text=json.dumps(payload))
    invoice = extract_invoice(VALID_PDF_BYTES, "application/pdf", client=client)

    assert invoice.line_items is not None
    assert invoice.line_items[0].unit_price.raw_text == "£25.00"
    assert invoice.line_items[0].unit_price.confidence == "low"
    assert invoice.subtotal.source_note is None
    assert invoice.subtotal.confidence is None
    assert any("line_items[0].unit_price" in flag for flag in invoice.review_flags)
    assert any("line_items[0].amount: missing source_note" in flag for flag in invoice.review_flags)
    assert any("subtotal: missing source_note" in flag for flag in invoice.review_flags)
    assert any("tax: missing confidence" in flag for flag in invoice.review_flags)
    assert any("total: missing source_note" in flag for flag in invoice.review_flags)
