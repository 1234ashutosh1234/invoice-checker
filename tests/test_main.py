"""Endpoint tests for app/main.py using FastAPI TestClient."""

import base64
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from fastapi.testclient import TestClient
from google import genai
from google.genai import types
import httpx2
import pytest

from app.duplicates import DEFAULT_DB_PATH, init_db, list_records, resolve_db_path
from app.extractor import (
    GEMINI_BUSY_MESSAGE,
    GEMINI_UNAVAILABLE_MESSAGE,
    MAX_EXTRACTION_ATTEMPTS,
    MAX_FILE_SIZE_BYTES,
    ExtractionAPIError,
    ExtractorConfigError,
    InvalidExtractionResponseError,
    build_http_options,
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


def _complete_valid_payload_json() -> str:
    inv_date = (date.today() - timedelta(days=2)).isoformat()
    due_date = (date.today() + timedelta(days=28)).isoformat()
    return json.dumps(
        {
            "vendor_name": {"value": "Northside Supplies Ltd", "source_note": "header", "confidence": "high"},
            "vendor_address": {"value": "10 High Street", "source_note": "header", "confidence": "high"},
            "invoice_number": {"value": "INV-9001", "source_note": "header", "confidence": "high"},
            "invoice_date": {"value": inv_date, "source_note": "header", "confidence": "high"},
            "due_date": {"value": due_date, "source_note": "header", "confidence": "high"},
            "currency": {"value": "GBP", "source_note": "totals", "confidence": "high"},
            "purchase_order": {"value": None, "source_note": None, "confidence": None},
            "line_items": [
                {
                    "description": {"value": "Office supplies", "source_note": "row 1", "confidence": "high"},
                    "quantity": {"value": "2", "source_note": "row 1", "confidence": "high"},
                    "unit_price": {"value": "50.00", "raw_text": "£50.00", "source_note": "row 1", "confidence": "high"},
                    "amount": {"value": "100.00", "raw_text": "£100.00", "source_note": "row 1", "confidence": "high"},
                }
            ],
            "subtotal": {"value": "100.00", "raw_text": "£100.00", "source_note": "totals", "confidence": "high"},
            "tax": {"value": "20.00", "raw_text": "£20.00", "source_note": "totals", "confidence": "high"},
            "total": {"value": "120.00", "raw_text": "£120.00", "source_note": "totals", "confidence": "high"},
            "document_type": {"value": "invoice", "source_note": "title", "confidence": "high"},
        }
    )


def test_post_analyze_failed_503_creates_no_record_or_pending_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "failed_extract.db"
    init_db(db_path)
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-placeholder")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "gemini-3.8-flash")
    monkeypatch.setattr("time.sleep", lambda _s: None)

    called_models: list[str] = []

    def failing_handler(request: httpx2.Request) -> httpx2.Response:
        called_models.append(request.url.path.split("/models/", 1)[1].split(":", 1)[0])
        return httpx2.Response(
            503,
            json={"error": {"code": 503, "message": "UNAVAILABLE", "status": "UNAVAILABLE"}},
        )

    sdk_client = genai.Client(
        api_key="test-key-placeholder",
        http_options=types.HttpOptions(
            httpx_client=httpx2.Client(transport=httpx2.MockTransport(failing_handler)),
            retry_options=build_http_options().retry_options,
        ),
    )
    monkeypatch.setattr("app.extractor._get_gemini_client", lambda _key: sdk_client)

    with TestClient(app) as local_client:
        resp = local_client.post(
            "/analyze",
            files={"file": ("busy.pdf", VALID_PDF_BYTES, "application/pdf")},
        )
        assert resp.status_code == 502
        assert resp.json()["detail"] == GEMINI_UNAVAILABLE_MESSAGE
        assert called_models == ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.8-flash"]
        assert list_records(db_path) == []

        conn = sqlite3.connect(str(db_path))
        try:
            pending_count = conn.execute("SELECT COUNT(*) FROM pending_analyses").fetchone()[0]
            invoice_count = conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]
        finally:
            conn.close()

        assert pending_count == 0
        assert invoice_count == 0

        # Ensure POST /records cannot record without a valid pending analysis.
        record_attempt = local_client.post(
            "/records",
            files={"file": ("busy.pdf", VALID_PDF_BYTES, "application/pdf")},
            data={
                "analysis_id": "nonexistent-after-failure",
                "invoice_json": _complete_valid_payload_json(),
            },
        )
        assert record_attempt.status_code == 400
        assert list_records(db_path) == []


def test_post_analyze_cooldown_and_recovery_preserve_db_integrity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "cooldown_recovery.db"
    init_db(db_path)
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-placeholder")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("GEMINI_CIRCUIT_COOLDOWN_SECONDS", "30")

    clock = [1000.0]
    monkeypatch.setattr("app.extractor.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("time.sleep", lambda _s: None)

    calls = 0
    upstream_healthy = False
    payload_json = _complete_valid_payload_json()

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if not upstream_healthy:
            return httpx2.Response(
                503,
                json={"error": {"code": 503, "message": "UNAVAILABLE"}},
            )
        return httpx2.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": payload_json}]}}]},
        )

    sdk_client = genai.Client(
        api_key="test-key-placeholder",
        http_options=types.HttpOptions(
            httpx_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
            retry_options=build_http_options().retry_options,
        ),
    )
    monkeypatch.setattr("app.extractor._get_gemini_client", lambda _key: sdk_client)

    with TestClient(app) as local_client:
        # 1. Both models fail -> opens cooldown.
        r1 = local_client.post("/analyze", files={"file": ("one.pdf", VALID_PDF_BYTES, "application/pdf")})
        assert r1.status_code == 502
        assert r1.json()["detail"] == GEMINI_UNAVAILABLE_MESSAGE
        assert calls == 3

        # 2. Immediate follow-ups hit circuit breaker -> zero Gemini HTTP requests, zero DB rows, decreasing Retry-After.
        clock[0] += 5.0
        r2 = local_client.post("/analyze", files={"file": ("one.pdf", VALID_PDF_BYTES, "application/pdf")})
        assert r2.status_code == 502
        assert r2.headers.get("Retry-After") == "25"
        assert "25 seconds" in r2.json()["detail"]
        assert "not been recorded" in r2.json()["detail"]
        assert calls == 3

        clock[0] += 5.0
        r2b = local_client.post("/analyze", files={"file": ("one.pdf", VALID_PDF_BYTES, "application/pdf")})
        assert r2b.status_code == 502
        assert r2b.headers.get("Retry-After") == "20"
        assert "20 seconds" in r2b.json()["detail"]
        assert calls == 3

        conn = sqlite3.connect(str(db_path))
        try:
            assert conn.execute("SELECT COUNT(*) FROM pending_analyses").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 0
        finally:
            conn.close()

        # 3. After cooldown expires and upstream recovers, analysis succeeds and recording works once.
        clock[0] += 26.0
        upstream_healthy = True
        r3 = local_client.post("/analyze", files={"file": ("one.pdf", VALID_PDF_BYTES, "application/pdf")})
        assert r3.status_code == 200
        assert calls == 4
        data = r3.json()
        assert data["verdict"] == "SAFE_TO_REVIEW_QUICKLY"
        assert list_records(db_path) == []

        rec = local_client.post(
            "/records",
            files={"file": ("one.pdf", VALID_PDF_BYTES, "application/pdf")},
            data={"analysis_id": data["analysis_id"], "invoice_json": json.dumps(data["invoice"])},
        )
        assert rec.status_code == 201
        assert len(list_records(db_path)) == 1


def test_post_analyze_primary_503_then_backup_invalid_schema_creates_no_db_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "backup_bad_schema.db"
    init_db(db_path)
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-placeholder")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "gemini-3.8-flash")
    monkeypatch.setattr("time.sleep", lambda _s: None)

    bad_schema_json = json.dumps({"document_type": {"value": "purchase_order"}, "total": {"value": "oops"}})

    def handler(request: httpx2.Request) -> httpx2.Response:
        model_id = request.url.path.split("/models/", 1)[1].split(":", 1)[0]
        if model_id == "gemini-3.5-flash-lite":
            return httpx2.Response(503, json={"error": {"code": 503, "message": "UNAVAILABLE"}})
        return httpx2.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": bad_schema_json}]}}]},
        )

    sdk_client = genai.Client(
        api_key="test-key-placeholder",
        http_options=types.HttpOptions(
            httpx_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
            retry_options=build_http_options().retry_options,
        ),
    )
    monkeypatch.setattr("app.extractor._get_gemini_client", lambda _key: sdk_client)

    with TestClient(app) as local_client:
        resp = local_client.post(
            "/analyze",
            files={"file": ("bad_backup.pdf", VALID_PDF_BYTES, "application/pdf")},
        )
        assert resp.status_code == 502
        conn = sqlite3.connect(str(db_path))
        try:
            assert conn.execute("SELECT COUNT(*) FROM pending_analyses").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 0
        finally:
            conn.close()


def test_post_analyze_recovers_on_second_attempt_without_auto_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "retry_recover.db"
    init_db(db_path)
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-placeholder")
    monkeypatch.setattr("time.sleep", lambda _s: None)

    payload_json = _complete_valid_payload_json()
    calls = 0

    def flaky_handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx2.Response(
                503,
                json={"error": {"code": 503, "message": "Overloaded", "status": "UNAVAILABLE"}},
            )
        return httpx2.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": payload_json}]}}]},
        )

    sdk_client = genai.Client(
        api_key="test-key-placeholder",
        http_options=types.HttpOptions(
            httpx_client=httpx2.Client(transport=httpx2.MockTransport(flaky_handler)),
            retry_options=build_http_options().retry_options,
        ),
    )
    monkeypatch.setattr("app.extractor._get_gemini_client", lambda _key: sdk_client)

    with TestClient(app) as local_client:
        analyze_resp = local_client.post(
            "/analyze",
            files={"file": ("recovered.pdf", VALID_PDF_BYTES, "application/pdf")},
        )
        assert analyze_resp.status_code == 200
        data = analyze_resp.json()
        assert calls == 2
        assert data["verdict"] == "SAFE_TO_REVIEW_QUICKLY"
        assert data["analysis_id"]
        # Analyzing after retry never auto-records into invoices history.
        assert list_records(db_path) == []

        rec_resp = local_client.post(
            "/records",
            files={"file": ("recovered.pdf", VALID_PDF_BYTES, "application/pdf")},
            data={
                "analysis_id": data["analysis_id"],
                "invoice_json": json.dumps(data["invoice"]),
            },
        )
        assert rec_resp.status_code == 201
        assert len(list_records(db_path)) == 1

        # Reusing the single-use analysis_id is blocked (409).
        reuse_resp = local_client.post(
            "/records",
            files={"file": ("recovered.pdf", VALID_PDF_BYTES, "application/pdf")},
            data={
                "analysis_id": data["analysis_id"],
                "invoice_json": json.dumps(data["invoice"]),
            },
        )
        assert reuse_resp.status_code == 409
        assert len(list_records(db_path)) == 1


def test_get_records_disables_caching_and_returns_newly_recorded_invoice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "refresh_history.db"
    init_db(db_path)
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)

    payload_invoice = Invoice.model_validate(json.loads(_complete_valid_payload_json()))
    monkeypatch.setattr("app.main.extract_invoice", lambda _b, _m: payload_invoice)

    with TestClient(app) as local_client:
        initial_resp = local_client.get("/records")
        assert initial_resp.status_code == 200
        assert "no-store" in initial_resp.headers.get("cache-control", "").lower()
        assert initial_resp.headers.get("pragma", "").lower() == "no-cache"
        assert initial_resp.json() == []

        analyze_resp = local_client.post(
            "/analyze",
            files={"file": ("fresh.pdf", VALID_PDF_BYTES, "application/pdf")},
        )
        assert analyze_resp.status_code == 200
        analysis_id = analyze_resp.json()["analysis_id"]

        rec_resp = local_client.post(
            "/records",
            files={"file": ("fresh.pdf", VALID_PDF_BYTES, "application/pdf")},
            data={
                "analysis_id": analysis_id,
                "invoice_json": json.dumps(analyze_resp.json()["invoice"]),
            },
        )
        assert rec_resp.status_code == 201

        refreshed_resp = local_client.get("/records")
        assert refreshed_resp.status_code == 200
        assert "no-store" in refreshed_resp.headers.get("cache-control", "").lower()
        records = refreshed_resp.json()
        assert len(records) == 1
        assert records[0]["invoice_number_normalized"] == "9001"
        assert records[0]["filename"] == "fresh.pdf"


def test_frontend_refresh_history_wiring() -> None:
    static_dir = Path(__file__).resolve().parent.parent / "app" / "static"
    index_html = (static_dir / "index.html").read_text(encoding="utf-8")
    app_js = (static_dir / "app.js").read_text(encoding="utf-8")

    assert 'id="refresh-history-btn"' in index_html
    assert 'id="history-status"' in index_html
    assert 'id="history-error"' in index_html
    assert 'id="history-body"' in index_html

    assert 'cache: "no-store"' in app_js
    assert "isRefreshingHistory" in app_js
    assert 'els["refresh-history-btn"].addEventListener("click"' in app_js
    assert "loadHistory({ announce: true })" in app_js
    assert "innerHTML" not in app_js or "never insert untrusted" in app_js.lower()
    # Ensure zero executable .innerHTML assignments exist anywhere in app.js
    assert ".innerHTML" not in app_js


def test_analyze_always_invokes_gemini_extractor_never_expected_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "live_only.db"
    init_db(db_path)
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)
    monkeypatch.setenv("INVOICE_DEMO_MODE", "true")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "none")

    clean_pdf_path = Path(__file__).resolve().parent.parent / "sample_invoices" / "clean_01.pdf"
    clean_bytes = clean_pdf_path.read_bytes()

    with TestClient(app) as local_client:
        # 1. Missing GEMINI_API_KEY fails rather than falling back to expected.json fixtures.
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        no_key_resp = local_client.post(
            "/analyze",
            files={"file": ("clean_01.pdf", clean_bytes, "application/pdf")},
        )
        assert no_key_resp.status_code == 503
        assert "GEMINI_API_KEY" in no_key_resp.json()["detail"]

        # 2. Normal upload goes through Gemini extraction + deterministic validation, not expected.json.
        monkeypatch.setenv("GEMINI_API_KEY", "test-key-placeholder")
        monkeypatch.setattr("time.sleep", lambda _s: None)
        payload = json.loads(_complete_valid_payload_json())
        payload["vendor_name"]["value"] = "Live Gemini Extracted Ltd"
        payload_json = json.dumps(payload)

        called_models: list[str] = []

        def live_handler(request: httpx2.Request) -> httpx2.Response:
            called_models.append(request.url.path.split("/models/", 1)[1].split(":", 1)[0])
            return httpx2.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": payload_json}]}}]},
            )

        sdk_client = genai.Client(
            api_key="test-key-placeholder",
            http_options=types.HttpOptions(
                httpx_client=httpx2.Client(transport=httpx2.MockTransport(live_handler)),
                retry_options=build_http_options().retry_options,
            ),
        )
        monkeypatch.setattr("app.extractor._get_gemini_client", lambda _key: sdk_client)

        ok_resp = local_client.post(
            "/analyze",
            files={"file": ("clean_01.pdf", clean_bytes, "application/pdf")},
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert called_models == ["gemini-3.5-flash-lite"]
        assert body["invoice"]["vendor_name"]["value"] == "Live Gemini Extracted Ltd"
        assert body["verdict"] == "SAFE_TO_REVIEW_QUICKLY"
        assert list_records(db_path) == []

        # 3. Failed Gemini 503 creates no pending analysis and no invoice record.
        def failing_handler(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(503, json={"error": {"code": 503, "message": "UNAVAILABLE"}})

        failing_client = genai.Client(
            api_key="test-key-placeholder",
            http_options=types.HttpOptions(
                httpx_client=httpx2.Client(transport=httpx2.MockTransport(failing_handler)),
                retry_options=build_http_options().retry_options,
            ),
        )
        monkeypatch.setattr("app.extractor._get_gemini_client", lambda _key: failing_client)

        fail_resp = local_client.post(
            "/analyze",
            files={"file": ("clean_01.pdf", clean_bytes, "application/pdf")},
        )
        assert fail_resp.status_code == 502
        assert fail_resp.json()["detail"] == GEMINI_BUSY_MESSAGE

        conn = sqlite3.connect(str(db_path))
        try:
            # Only 1 pending_analyses row from the successful call #2; zero from failed call #3.
            assert conn.execute("SELECT COUNT(*) FROM pending_analyses").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 0
        finally:
            conn.close()


def test_offline_demo_banner_and_endpoint_removed() -> None:
    static_dir = Path(__file__).resolve().parent.parent / "app" / "static"
    index_html = (static_dir / "index.html").read_text(encoding="utf-8")
    app_js = (static_dir / "app.js").read_text(encoding="utf-8")
    style_css = (static_dir / "style.css").read_text(encoding="utf-8")

    # Preserve synthetic-demo warning notice; remove offline demo banners/state.
    assert "Synthetic demo tool:" in index_html
    assert "OFFLINE DEMO MODE" not in index_html
    assert "offline-demo-banner" not in index_html
    assert "extraction-source-note" not in index_html
    assert "offline-demo-banner" not in app_js
    assert "/demo-status" not in app_js
    assert "offline_demo" not in app_js
    assert "offline-demo-banner" not in style_css

    with TestClient(app) as local_client:
        assert local_client.get("/demo-status").status_code == 404


def test_frontend_retry_and_single_cooldown_error_wiring() -> None:
    app_js = (
        Path(__file__).resolve().parent.parent / "app" / "static" / "app.js"
    ).read_text(encoding="utf-8")

    # Try again must actually resubmit POST /analyze via analyzeSelectedFile and guard duplicate submits.
    assert 'els["retry-analyze-btn"].addEventListener("click", analyzeSelectedFile)' in app_js
    assert "if (!state.selectedFile || state.isBusy || state.cooldownActive) return;" in app_js

    # Must not duplicate /analyze errors into the upload-error box (causes contradictory banners).
    analyze_block = app_js.split("async function analyzeSelectedFile()", 1)[1].split(
        "async function recordReviewedInvoice()", 1
    )[0]
    assert "showUploadError(" not in analyze_block.split("if (!response.ok)", 1)[1]
    assert "clearUploadError();" in analyze_block.split("if (!response.ok)", 1)[1]
    assert 'response.headers.get("Retry-After")' in analyze_block

    # Buttons must stay disabled during active cooldown and re-enable on countdown completion.
    assert "const blockAnalyze = busy || !state.selectedFile || state.cooldownActive;" in app_js
    assert "state.cooldownActive = false;" in app_js
    assert "setBusy(state.isBusy, false);" in app_js


def test_post_analyze_half_open_probe_closes_circuit_for_immediate_second_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "half_open_followup.db"
    init_db(db_path)
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-placeholder")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "none")
    monkeypatch.setenv("GEMINI_CIRCUIT_COOLDOWN_SECONDS", "5")

    clock = [2000.0]
    monkeypatch.setattr("app.extractor.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("time.sleep", lambda _s: None)

    calls = 0
    upstream_healthy = False
    payload_json = _complete_valid_payload_json()

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if not upstream_healthy:
            return httpx2.Response(
                503,
                json={"error": {"code": 503, "message": "UNAVAILABLE"}},
            )
        return httpx2.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": payload_json}]}}]},
        )

    sdk_client = genai.Client(
        api_key="test-key-placeholder",
        http_options=types.HttpOptions(
            httpx_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
            retry_options=build_http_options().retry_options,
        ),
    )
    monkeypatch.setattr("app.extractor._get_gemini_client", lambda _key: sdk_client)

    with TestClient(app) as local_client:
        # 1. Transient 503 trips circuit (2 primary attempts, 0 DB writes).
        r1 = local_client.post(
            "/analyze",
            files={"file": ("first.pdf", VALID_PDF_BYTES, "application/pdf")},
        )
        assert r1.status_code == 502
        assert r1.headers.get("Retry-After") == "5"
        assert calls == 2

        # 2. Advance past 5s cooldown -> HALF_OPEN probe succeeds and closes circuit.
        clock[0] += 6.0
        upstream_healthy = True
        r2 = local_client.post(
            "/analyze",
            files={"file": ("first.pdf", VALID_PDF_BYTES, "application/pdf")},
        )
        assert r2.status_code == 200
        assert calls == 3

        # 3. Immediate second PDF (t += 0) succeeds cleanly without any cooldown.
        second_pdf = b"%PDF-1.7\n%second-invoice-payload"
        r3 = local_client.post(
            "/analyze",
            files={"file": ("second.pdf", second_pdf, "application/pdf")},
        )
        assert r3.status_code == 200
        assert calls == 4
        assert list_records(db_path) == []

        conn = sqlite3.connect(str(db_path))
        try:
            # Two successful analyses created 2 pending_analyses; the failed call created 0.
            assert conn.execute("SELECT COUNT(*) FROM pending_analyses").fetchone()[0] == 2
        finally:
            conn.close()


def _basic_auth_headers(username: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def test_database_path_env_configuration_and_directory_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    assert resolve_db_path() == DEFAULT_DB_PATH

    nested_db = tmp_path / "render_tmp" / "nested" / "invoices.db"
    assert not nested_db.parent.exists()
    monkeypatch.setenv("DATABASE_PATH", str(nested_db))
    assert resolve_db_path() == nested_db

    # Ensure app uses DATABASE_PATH when app.state.db_path is unset (default) and creates parent dirs.
    monkeypatch.setattr(app.state, "db_path", None, raising=False)
    monkeypatch.delenv("DEMO_AUTH_REQUIRED", raising=False)

    with TestClient(app) as local_client:
        assert nested_db.exists()
        assert nested_db.parent.is_dir()
        resp = local_client.get("/records")
        assert resp.status_code == 200
        assert resp.json() == []


def test_demo_auth_disabled_by_default_allows_local_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "local_default.db"
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)
    monkeypatch.delenv("DEMO_AUTH_REQUIRED", raising=False)

    with TestClient(app) as local_client:
        assert local_client.get("/").status_code == 200
        assert local_client.get("/health").status_code == 200
        assert local_client.get("/records").status_code == 200


def test_demo_auth_protects_all_routes_except_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db_path = tmp_path / "protected.db"
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)
    monkeypatch.setenv("DEMO_AUTH_REQUIRED", "true")
    monkeypatch.setenv("DEMO_ACCESS_USERNAME", "council-reviewer")
    monkeypatch.setenv("DEMO_ACCESS_PASSWORD", "s3cret-pass-phrase")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-placeholder")

    payload_json = _complete_valid_payload_json()
    monkeypatch.setattr(
        "app.main.extract_invoice",
        lambda _bytes, _mime: Invoice.model_validate(json.loads(payload_json)),
    )

    with caplog.at_level("DEBUG"):
        with TestClient(app) as local_client:
            # /health stays public without credentials.
            health = local_client.get("/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok"}

            # Protected routes reject unauthenticated requests with 401 + Basic challenge.
            for method, path in (
                ("GET", "/"),
                ("GET", "/static/app.js"),
                ("GET", "/docs"),
                ("GET", "/openapi.json"),
                ("GET", "/records"),
                ("POST", "/extract"),
                ("POST", "/analyze"),
                ("POST", "/records"),
                ("POST", "/records/reset"),
            ):
                resp = local_client.request(method, path)
                assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"
                assert "Basic" in resp.headers.get("WWW-Authenticate", "")

            # Wrong credentials and malformed Basic headers also return 401.
            assert local_client.get("/", headers=_basic_auth_headers("wrong", "s3cret-pass-phrase")).status_code == 401
            assert local_client.get("/", headers=_basic_auth_headers("council-reviewer", "wrong")).status_code == 401
            assert local_client.get("/", headers={"Authorization": "Basic !!!bad-base64!!!"}).status_code == 401
            assert local_client.get("/", headers={"Authorization": "Bearer abc"}).status_code == 401

            # Valid credentials access dashboard, static JS, docs, and complete analyze -> record safely.
            valid_headers = _basic_auth_headers("council-reviewer", "s3cret-pass-phrase")
            assert local_client.get("/", headers=valid_headers).status_code == 200
            assert local_client.get("/static/app.js", headers=valid_headers).status_code == 200
            assert local_client.get("/docs", headers=valid_headers).status_code == 200
            assert local_client.get("/openapi.json", headers=valid_headers).status_code == 200
            assert local_client.get("/records", headers=valid_headers).status_code == 200

            analyze_resp = local_client.post(
                "/analyze",
                headers=valid_headers,
                files={"file": ("clean.pdf", VALID_PDF_BYTES, "application/pdf")},
            )
            assert analyze_resp.status_code == 200
            analyzed = analyze_resp.json()
            assert analyzed["analysis_id"]

            rec_resp = local_client.post(
                "/records",
                headers=valid_headers,
                files={"file": ("clean.pdf", VALID_PDF_BYTES, "application/pdf")},
                data={
                    "analysis_id": analyzed["analysis_id"],
                    "invoice_json": json.dumps(analyzed["invoice"]),
                },
            )
            assert rec_resp.status_code == 201
            assert len(list_records(db_path)) == 1

            # Passwords and Authorization tokens must never be logged.
            full_logs = "\n".join(rec.getMessage() for rec in caplog.records)
            assert "s3cret-pass-phrase" not in full_logs
            assert "Basic " not in full_logs


def test_demo_auth_fails_closed_when_server_credentials_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "fail_closed.db"
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)
    monkeypatch.setenv("DEMO_AUTH_REQUIRED", "true")
    monkeypatch.delenv("DEMO_ACCESS_USERNAME", raising=False)
    monkeypatch.delenv("DEMO_ACCESS_PASSWORD", raising=False)

    with TestClient(app) as local_client:
        # /health still responds for Render liveness checks.
        assert local_client.get("/health").status_code == 200

        # Missing both username and password -> fail closed (503).
        assert local_client.get("/").status_code == 503
        assert local_client.get("/records").status_code == 503
        assert local_client.get("/records", headers=_basic_auth_headers("any", "any")).status_code == 503

        # Missing password only -> still fails closed (503).
        monkeypatch.setenv("DEMO_ACCESS_USERNAME", "only-user")
        assert local_client.get("/", headers=_basic_auth_headers("only-user", "")).status_code == 503
        assert local_client.get("/").status_code == 503

        # Missing username only -> still fails closed (503).
        monkeypatch.delenv("DEMO_ACCESS_USERNAME", raising=False)
        monkeypatch.setenv("DEMO_ACCESS_PASSWORD", "only-pass")
        assert local_client.get("/", headers=_basic_auth_headers("", "only-pass")).status_code == 503
