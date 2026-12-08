"""Security regression tests for High and Medium findings from Part 8 audit."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from google.genai import errors as genai_errors
from pydantic import ValidationError
import pytest

from app.duplicates import (
    DuplicateRecordError,
    compute_file_hash,
    init_db,
    list_records,
    record_invoice,
    save_pending_analysis,
)
from app.extractor import ExtractionAPIError, extract_invoice
from app.main import app
from app.models import DecimalField, ExtractedField, Invoice, MoneyField
from app.validator import validate_invoice

PDF_ONE = b"%PDF-1.7\n%security-test-one"
PDF_TWO = b"%PDF-1.7\n%security-test-two"


def _field(value: Any, source_note: str | None = "printed", confidence: str | None = "high") -> dict:
    return {"value": value, "source_note": source_note, "confidence": confidence}


def _money(value: str | None, raw_text: str | None = None) -> dict:
    return {
        "value": value,
        "raw_text": raw_text if raw_text is not None else (f"£{value}" if value else None),
        "source_note": "totals/table",
        "confidence": "high",
    }


def _make_valid_invoice(**overrides: Any) -> Invoice:
    inv_date = (date.today() - timedelta(days=2)).isoformat()
    due_date = (date.today() + timedelta(days=28)).isoformat()
    payload: dict[str, Any] = {
        "vendor_name": _field("SecTest Supplies Ltd"),
        "vendor_address": _field("1 Audit Way"),
        "invoice_number": _field("INV-9001"),
        "invoice_date": _field(inv_date),
        "due_date": _field(due_date),
        "currency": _field("GBP"),
        "purchase_order": _field(None, None, None),
        "line_items": [
            {
                "description": _field("Audit paper"),
                "quantity": _field("2"),
                "unit_price": _money("25.00", "£25.00"),
                "amount": _money("50.00", "£50.00"),
            }
        ],
        "subtotal": _money("50.00", "£50.00"),
        "tax": _money("10.00", "£10.00"),
        "total": _money("60.00", "£60.00"),
        "document_type": _field("invoice"),
    }
    payload.update(overrides)
    return Invoice.model_validate(payload)


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "sec_test.db"
    init_db(db_path)
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)
    with TestClient(app) as client:
        yield client, db_path


# --- M-1: Non-finite and extreme Decimal rejection ---


@pytest.mark.parametrize("bad_value", ["NaN", "Infinity", "-Infinity", "sNaN", "1e9999999", "1e-50"])
def test_non_finite_and_extreme_decimals_rejected(bad_value: str) -> None:
    with pytest.raises(ValidationError):
        DecimalField(value=bad_value)
    with pytest.raises(ValidationError):
        MoneyField(value=bad_value, raw_text="£0.00")


# --- M-2: Literal "null" string normalization ---


def test_literal_null_strings_normalized_to_none() -> None:
    assert ExtractedField[str](value="null").value is None
    assert ExtractedField[str](value="  NULL ").value is None
    assert ExtractedField[str](value="   ").value is None
    assert DecimalField(value="null").value is None

    inv = _make_valid_invoice(invoice_number=_field("null", "header", "high"))
    assert inv.invoice_number.value is None
    result = validate_invoice(inv)
    assert result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "invoice_number" and c.status == "fail" for c in result.checks)


# --- M-3: API error redaction ---


def test_gemini_error_redacts_api_keys_and_unexpected_internals() -> None:
    class KeyLeakingClient:
        class models:
            @staticmethod
            def generate_content(**_kwargs):
                raise genai_errors.APIError(
                    403,
                    {"error": {"message": "Request failed for key=AIzaSySecretKey1234567890ABCD"}},
                )

    with pytest.raises(ExtractionAPIError) as api_exc:
        extract_invoice(PDF_ONE, "application/pdf", client=KeyLeakingClient())
    assert "AIzaSySecretKey" not in api_exc.value.message
    assert "[REDACTED" in api_exc.value.message

    class InternalErrorClient:
        class models:
            @staticmethod
            def generate_content(**_kwargs):
                raise RuntimeError("Proxy Authorization: Bearer super-secret-jwt-token")

    with pytest.raises(ExtractionAPIError) as runtime_exc:
        extract_invoice(PDF_ONE, "application/pdf", client=InternalErrorClient())
    assert "super-secret-jwt-token" not in runtime_exc.value.message
    assert "Bearer" not in runtime_exc.value.message


# --- M-4: Filename sanitization ---


def test_malicious_filenames_are_sanitized(isolated_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _db_path = isolated_client
    inv = _make_valid_invoice()
    monkeypatch.setattr("app.main.extract_invoice", lambda _b, _m: inv)

    analyze_resp = client.post(
        "/analyze",
        files={"file": ("../../etc/passwd\x00\n", PDF_ONE, "application/pdf")},
    )
    assert analyze_resp.status_code == 200
    assert analyze_resp.json()["filename"] == "passwd"
    analysis_id = analyze_resp.json()["analysis_id"]

    rec_resp = client.post(
        "/records",
        files={"file": ("C:\\fakepath\\evil\\..\\clean.pdf\r", PDF_ONE, "application/pdf")},
        data={
            "analysis_id": analysis_id,
            "invoice_json": json.dumps(inv.model_dump(mode="json")),
        },
    )
    assert rec_resp.status_code == 201
    assert rec_resp.json()["filename"] == "clean.pdf"


# --- H-1: Strict single-use, expiring server-side analysis_id binding (no unanalyzed fallback) ---


def test_records_requires_valid_unexpired_single_use_analysis_id(
    isolated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_path = isolated_client
    server_invoice = _make_valid_invoice(invoice_number=_field("INV-SERVER-1"))
    server_json = json.dumps(server_invoice.model_dump(mode="json"))
    monkeypatch.setattr("app.main.extract_invoice", lambda _b, _m: server_invoice)

    # 0. Unanalyzed direct upload omitting analysis_id is rejected (fallback removed)
    missing_id_resp = client.post(
        "/records",
        files={"file": ("doc1.pdf", PDF_ONE, "application/pdf")},
        data={"invoice_json": server_json},
    )
    assert missing_id_resp.status_code == 422

    # Blank analysis_id is rejected
    blank_id_resp = client.post(
        "/records",
        files={"file": ("doc1.pdf", PDF_ONE, "application/pdf")},
        data={"analysis_id": "   ", "invoice_json": server_json},
    )
    assert blank_id_resp.status_code == 400

    analyze_resp = client.post(
        "/analyze",
        files={"file": ("doc1.pdf", PDF_ONE, "application/pdf")},
    )
    assert analyze_resp.status_code == 200
    analysis_id = analyze_resp.json()["analysis_id"]
    assert analysis_id

    # Missing invoice_json is rejected
    missing_json_resp = client.post(
        "/records",
        files={"file": ("doc1.pdf", PDF_ONE, "application/pdf")},
        data={"analysis_id": analysis_id},
    )
    assert missing_json_resp.status_code == 422

    # 1. Swapping the uploaded file against an existing analysis_id is rejected
    swapped_file_resp = client.post(
        "/records",
        files={"file": ("doc2.pdf", PDF_TWO, "application/pdf")},
        data={"analysis_id": analysis_id, "invoice_json": server_json},
    )
    assert swapped_file_resp.status_code == 400
    assert "does not match" in swapped_file_resp.json()["detail"].lower()

    # 2. Tampering with invoice_json under an analysis_id is rejected
    tampered_invoice = _make_valid_invoice(invoice_number=_field("INV-TAMPERED"))
    tampered_resp = client.post(
        "/records",
        files={"file": ("doc1.pdf", PDF_ONE, "application/pdf")},
        data={
            "analysis_id": analysis_id,
            "invoice_json": json.dumps(tampered_invoice.model_dump(mode="json")),
        },
    )
    assert tampered_resp.status_code == 400

    # 3. Unknown analysis_id is rejected
    unknown_id_resp = client.post(
        "/records",
        files={"file": ("doc1.pdf", PDF_ONE, "application/pdf")},
        data={"analysis_id": "nonexistent-analysis-id", "invoice_json": server_json},
    )
    assert unknown_id_resp.status_code == 400
    assert list_records(db_path) == []

    # 4. Valid analysis_id + matching file + matching invoice_json succeeds
    valid_resp = client.post(
        "/records",
        files={"file": ("doc1.pdf", PDF_ONE, "application/pdf")},
        data={"analysis_id": analysis_id, "invoice_json": server_json},
    )
    assert valid_resp.status_code == 201
    assert valid_resp.json()["invoice_number_normalized"] == "SERVER1"
    assert valid_resp.json()["file_hash"] == compute_file_hash(PDF_ONE)

    # 5. Reusing the same analysis_id after recording is rejected (409)
    reuse_resp = client.post(
        "/records",
        files={"file": ("doc1.pdf", PDF_ONE, "application/pdf")},
        data={"analysis_id": analysis_id, "invoice_json": server_json},
    )
    assert reuse_resp.status_code == 409
    assert "already been used" in reuse_resp.json()["detail"].lower()
    assert len(list_records(db_path)) == 1


def test_expired_pending_analysis_rejected(isolated_client) -> None:
    client, db_path = isolated_client
    inv = _make_valid_invoice()
    expired_aid = save_pending_analysis(
        inv,
        file_hash=compute_file_hash(PDF_ONE),
        db_path=db_path,
        ttl_seconds=-5,
    )

    resp = client.post(
        "/records",
        files={"file": ("expired.pdf", PDF_ONE, "application/pdf")},
        data={
            "analysis_id": expired_aid,
            "invoice_json": json.dumps(inv.model_dump(mode="json")),
        },
    )
    assert resp.status_code == 400
    assert "expired" in resp.json()["detail"].lower()
    assert list_records(db_path) == []


def test_concurrent_post_records_with_same_analysis_id_prevents_reuse(
    isolated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_path = isolated_client
    inv = _make_valid_invoice(invoice_number=_field("INV-CONC-1"))
    inv_json = json.dumps(inv.model_dump(mode="json"))
    monkeypatch.setattr("app.main.extract_invoice", lambda _b, _m: inv)

    aid = client.post(
        "/analyze",
        files={"file": ("conc.pdf", PDF_ONE, "application/pdf")},
    ).json()["analysis_id"]

    def post_once(_idx: int) -> int:
        resp = client.post(
            "/records",
            files={"file": ("conc.pdf", PDF_ONE, "application/pdf")},
            data={"analysis_id": aid, "invoice_json": inv_json},
        )
        return resp.status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(post_once, range(4)))

    assert statuses.count(201) == 1
    assert statuses.count(409) == 3
    assert len(list_records(db_path)) == 1


# --- H-2: Atomic duplicate protection under concurrent requests ---


def test_concurrent_record_invoice_prevents_duplicate_inserts(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent.db"
    init_db(db_path)
    inv = _make_valid_invoice()
    file_hash = compute_file_hash(PDF_ONE)

    def attempt_insert(_idx: int) -> str:
        try:
            record_invoice(inv, file_hash=file_hash, filename="concurrent.pdf", db_path=db_path)
            return "created"
        except DuplicateRecordError:
            return "duplicate"

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(attempt_insert, range(4)))

    assert results.count("created") == 1
    assert results.count("duplicate") == 3
    assert len(list_records(db_path)) == 1
