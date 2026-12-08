"""Unit and API tests for duplicate detection and reviewed history in app/duplicates.py and app/main.py."""

from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.duplicates import (
    compute_file_hash,
    find_duplicates,
    init_db,
    list_records,
    normalize_invoice_number,
    normalize_vendor,
    record_invoice,
    save_pending_analysis,
)
from app.main import app
from app.models import Invoice

VALID_PDF_BYTES = b"%PDF-1.7\n%invoice-one"
OTHER_PDF_BYTES = b"%PDF-1.7\n%invoice-two"


def _field(value: Any, source_note: str | None = "printed on page", confidence: str | None = "high") -> dict:
    return {"value": value, "source_note": source_note, "confidence": confidence}


def _money(
    value: str | None,
    raw_text: str | None = None,
    source_note: str | None = "totals/table",
    confidence: str | None = "high",
) -> dict:
    if raw_text is None and value is not None:
        raw_text = f"£{value}"
    return {
        "value": value,
        "raw_text": raw_text,
        "source_note": source_note,
        "confidence": confidence,
    }


def _make_invoice(**overrides: Any) -> Invoice:
    inv_date = (date.today() - timedelta(days=3)).isoformat()
    due_date = (date.today() + timedelta(days=27)).isoformat()
    payload: dict[str, Any] = {
        "vendor_name": _field("ABC Supplies Ltd", "top-left header"),
        "vendor_address": _field("10 High Street", "below vendor"),
        "invoice_number": _field("INV-0042", "top-right header"),
        "invoice_date": _field(inv_date, "top-right header"),
        "due_date": _field(due_date, "top-right header"),
        "currency": _field("GBP", "currency line"),
        "purchase_order": _field(None, None, None),
        "line_items": [
            {
                "description": _field("Office paper", "row 1"),
                "quantity": _field("2", "row 1"),
                "unit_price": _money("25.00", "£25.00", "row 1"),
                "amount": _money("50.00", "£50.00", "row 1"),
            }
        ],
        "subtotal": _money("50.00", "£50.00", "totals"),
        "tax": _money("10.00", "£10.00", "totals"),
        "total": _money("60.00", "£60.00", "totals"),
        "document_type": _field("invoice", "title"),
    }
    payload.update(overrides)
    return Invoice.model_validate(payload)


# --- Normalization unit tests ---


def test_vendor_suffix_and_punctuation_normalization() -> None:
    assert normalize_vendor("ABC Supplies Ltd") == "abc supplies"
    assert normalize_vendor("ABC Supplies") == "abc supplies"
    assert normalize_vendor("ABC Supplies, Ltd.") == "abc supplies"
    assert normalize_vendor("ABC Supplies Limited") == "abc supplies"
    assert normalize_vendor("ABC Supplies PLC") == "abc supplies"
    assert normalize_vendor("ABC Supplies, P.L.C.") == "abc supplies"
    assert normalize_vendor("ABC   Supplies,  Inc.") == "abc supplies"
    assert normalize_vendor("North-Side  Civil Works, Corp. Ltd.") == "north side civil works"
    assert normalize_vendor(None) == ""
    assert normalize_vendor("   ") == ""


def test_invoice_number_normalization_variants_and_collisions() -> None:
    # Equivalent variants must match
    assert normalize_invoice_number("INV-0042") == "42"
    assert normalize_invoice_number("inv 42") == "42"
    assert normalize_invoice_number("42") == "42"
    assert normalize_invoice_number("INV0042") == "42"
    assert normalize_invoice_number("INVOICE #0042") == "42"

    # Meaningful alphabetic prefixes/parts must be preserved
    assert normalize_invoice_number("CN-0042") == "CN42"
    assert normalize_invoice_number("AB-0042") == "AB42"
    assert normalize_invoice_number("AB 42") == "AB42"
    assert normalize_invoice_number("PO-0042") == "PO42"
    assert normalize_invoice_number("INVO-42") == "INVO42"
    assert normalize_invoice_number("INVENTORY-0042") == "INVENTORY42"
    assert normalize_invoice_number("CN-0042") != normalize_invoice_number("INV-0042")
    assert normalize_invoice_number("INVO-42") != normalize_invoice_number("INV-0042")
    assert normalize_invoice_number("INVENTORY-0042") != normalize_invoice_number("INV-0042")

    # Digit-group boundary collisions avoided
    assert normalize_invoice_number("2026-0042") == "2026-42"
    assert normalize_invoice_number("2026-42") == "2026-42"
    assert normalize_invoice_number("20260-042") == "20260-42"
    assert normalize_invoice_number("2026-0042") != normalize_invoice_number("20260-042")

    assert normalize_invoice_number("000") == "0"
    assert normalize_invoice_number(None) is None
    assert normalize_invoice_number("  --- ") is None


# --- Duplicate matching unit tests ---


def test_empty_database_returns_no_duplicates(tmp_path: Path) -> None:
    db_path = tmp_path / "empty.db"
    init_db(db_path)
    inv = _make_invoice()
    assert find_duplicates(inv, file_hash=compute_file_hash(VALID_PDF_BYTES), db_path=db_path) == []


def test_exact_file_hash_duplicate_has_highest_priority(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    file_hash = compute_file_hash(VALID_PDF_BYTES)
    earlier = _make_invoice()
    recorded = record_invoice(earlier, file_hash=file_hash, filename="orig.pdf", db_path=db_path)

    # Identical bytes should match EXACT_FILE even if vendor/number also match
    matches = find_duplicates(_make_invoice(), file_hash=file_hash, db_path=db_path)
    assert len(matches) == 1
    match = matches[0]
    assert match.match_type == "EXACT_FILE"
    assert match.matched_record.id == recorded.id
    assert match.matched_record.filename == "orig.pdf"
    assert match.matched_record.invoice_date == earlier.invoice_date.value
    assert match.matched_record.total == Decimal("60.00")
    assert match.matched_record.currency == "GBP"


def test_same_vendor_and_invoice_number_duplicate(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    record_invoice(
        _make_invoice(vendor_name=_field("ABC Supplies Ltd"), invoice_number=_field("INV-0042")),
        file_hash=compute_file_hash(VALID_PDF_BYTES),
        filename="first.pdf",
        db_path=db_path,
    )

    incoming = _make_invoice(vendor_name=_field("ABC Supplies"), invoice_number=_field("42"))
    matches = find_duplicates(incoming, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path)

    assert len(matches) == 1
    assert matches[0].match_type == "SAME_VENDOR_INVOICE"
    assert matches[0].matched_record.vendor_normalized == "abc supplies"
    assert matches[0].matched_record.invoice_number_normalized == "42"


def test_likely_duplicate_same_vendor_date_total_currency_different_number(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    record_invoice(
        _make_invoice(invoice_number=_field("INV-0042")),
        file_hash=compute_file_hash(VALID_PDF_BYTES),
        db_path=db_path,
    )

    # Different invoice number and missing invoice number should both trigger LIKELY_DUPLICATE
    diff_num = _make_invoice(invoice_number=_field("INV-0099"))
    matches_diff = find_duplicates(diff_num, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path)
    assert len(matches_diff) == 1
    assert matches_diff[0].match_type == "LIKELY_DUPLICATE"

    missing_num = _make_invoice(invoice_number=_field(None, None, None))
    matches_missing = find_duplicates(missing_num, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path)
    assert len(matches_missing) == 1
    assert matches_missing[0].match_type == "LIKELY_DUPLICATE"


def test_possible_duplicate_via_difflib_similarity(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    record_invoice(
        _make_invoice(vendor_name=_field("Northside Office Supplies Ltd"), invoice_number=_field("INV-77")),
        file_hash=compute_file_hash(VALID_PDF_BYTES),
        db_path=db_path,
    )

    # Minor typo/variation (> 0.85 similarity) + same normalized invoice number
    typo_vendor = _make_invoice(
        vendor_name=_field("Northside Office Supply Ltd"),
        invoice_number=_field("77"),
        total=_money("99.00"),
    )
    matches = find_duplicates(typo_vendor, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path)
    assert len(matches) == 1
    assert matches[0].match_type == "POSSIBLE_DUPLICATE"
    assert matches[0].similarity is not None and matches[0].similarity > 0.85

    # Clearly different vendor (<= 0.85 similarity) must not match
    unrelated = _make_invoice(vendor_name=_field("Westgate Timber Co"), invoice_number=_field("77"))
    assert find_duplicates(unrelated, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path) == []


def test_different_vendors_different_currencies_different_numbers_and_missing_fields(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    record_invoice(
        _make_invoice(
            vendor_name=_field("Alpha Cleaning Ltd"),
            invoice_number=_field(None, None, None),
            currency=_field("GBP"),
            total=_money("60.00"),
        ),
        file_hash=compute_file_hash(VALID_PDF_BYTES),
        db_path=db_path,
    )

    # Two missing invoice numbers with different totals/dates must NOT match as SAME_VENDOR_INVOICE
    missing_num_other_total = _make_invoice(
        vendor_name=_field("Alpha Cleaning Ltd"),
        invoice_number=_field("", None, None),
        currency=_field("GBP"),
        total=_money("95.00"),
    )
    assert find_duplicates(missing_num_other_total, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path) == []

    # Different vendor with identical total, date, currency -> no duplicate
    other_vendor = _make_invoice(
        vendor_name=_field("Omega Catering Ltd"),
        invoice_number=_field(None, None, None),
        currency=_field("GBP"),
        total=_money("60.00"),
    )
    assert find_duplicates(other_vendor, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path) == []

    # Same vendor, date, total, missing number, but EUR != GBP -> no duplicate
    eur_invoice = _make_invoice(
        vendor_name=_field("Alpha Cleaning Ltd"),
        invoice_number=_field(None, None, None),
        currency=_field("EUR"),
        total=_money("60.00"),
    )
    assert find_duplicates(eur_invoice, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path) == []

    # Same vendor, different invoice number, different total -> no duplicate
    different_inv = _make_invoice(
        vendor_name=_field("Alpha Cleaning Ltd"),
        invoice_number=_field("INV-500"),
        total=_money("75.00"),
    )
    assert find_duplicates(different_inv, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path) == []


def test_missing_dates_or_totals_never_match_likely_duplicate(tmp_path: Path) -> None:
    db_path = tmp_path / "null_fields.db"
    record_invoice(
        _make_invoice(
            vendor_name=_field("Beta Services Ltd"),
            invoice_number=_field("INV-10"),
            invoice_date=_field(None, None, None),
            total=_money(None, None, None, None),
        ),
        file_hash=compute_file_hash(VALID_PDF_BYTES),
        db_path=db_path,
    )

    incoming = _make_invoice(
        vendor_name=_field("Beta Services Ltd"),
        invoice_number=_field("INV-11"),
        invoice_date=_field(None, None, None),
        total=_money(None, None, None, None),
    )
    assert find_duplicates(incoming, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path) == []


def test_multiple_historical_records_sorted_by_priority(tmp_path: Path) -> None:
    db_path = tmp_path / "multi.db"
    h1 = compute_file_hash(b"%PDF-1.7\nrec1")
    h2 = compute_file_hash(b"%PDF-1.7\nrec2")
    h3 = compute_file_hash(b"%PDF-1.7\nrec3")
    h4 = compute_file_hash(b"%PDF-1.7\nrec4")

    # Insert in reverse priority order to confirm priority sorting
    record_invoice(
        _make_invoice(vendor_name=_field("ABC Office Supplies Ltd"), invoice_number=_field("INV-500"), total=_money("999.00")),
        file_hash=h4,
        db_path=db_path,
    )
    record_invoice(
        _make_invoice(vendor_name=_field("ABC Office Supply Ltd"), invoice_number=_field("INV-501"), total=_money("60.00")),
        file_hash=h3,
        db_path=db_path,
    )
    record_invoice(
        _make_invoice(vendor_name=_field("ABC Office Supply Ltd"), invoice_number=_field("INV-500"), total=_money("123.00")),
        file_hash=h2,
        db_path=db_path,
    )
    record_invoice(
        _make_invoice(vendor_name=_field("Unrelated Co"), invoice_number=_field("INV-999"), total=_money("1.00")),
        file_hash=h1,
        db_path=db_path,
    )

    incoming = _make_invoice(
        vendor_name=_field("ABC Office Supply Ltd"),
        invoice_number=_field("500"),
        total=_money("60.00"),
    )
    matches = find_duplicates(incoming, file_hash=h1, db_path=db_path)
    assert [m.match_type for m in matches] == [
        "EXACT_FILE",
        "SAME_VENDOR_INVOICE",
        "LIKELY_DUPLICATE",
        "POSSIBLE_DUPLICATE",
    ]


def test_database_isolation_between_separate_sqlite_files(tmp_path: Path) -> None:
    db_a = tmp_path / "council_a.db"
    db_b = tmp_path / "council_b.db"
    inv = _make_invoice()
    file_hash = compute_file_hash(VALID_PDF_BYTES)

    record_invoice(inv, file_hash=file_hash, filename="a.pdf", db_path=db_a)

    assert len(list_records(db_a)) == 1
    assert list_records(db_b) == []
    assert find_duplicates(inv, file_hash=file_hash, db_path=db_b) == []


# --- API tests for /analyze, /records, and dev-only /records/reset ---


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "api_test.db"
    init_db(db_path)
    monkeypatch.setattr(app.state, "db_path", db_path, raising=False)
    with TestClient(app) as client:
        yield client, db_path


def test_analyze_non_duplicate_and_does_not_auto_record(
    isolated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_path = isolated_client
    sample_invoice = _make_invoice()

    monkeypatch.setattr("app.main.extract_invoice", lambda _b, _m: sample_invoice)

    resp = client.post(
        "/analyze",
        files={"file": ("smoke.pdf", VALID_PDF_BYTES, "application/pdf")},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] == "SAFE_TO_REVIEW_QUICKLY"
    assert body["duplicates"] == []
    assert body["reasons"] == []
    assert body["file_hash"] == compute_file_hash(VALID_PDF_BYTES)
    assert len(body["checks"]) > 0

    # Analyzing must never auto-insert into SQLite history
    assert list_records(db_path) == []
    assert client.get("/records").json() == []


def test_records_post_computes_hash_revalidates_and_drives_duplicate_verdicts(
    isolated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _db_path = isolated_client
    first_invoice = _make_invoice(vendor_name=_field("ABC Supplies Ltd"), invoice_number=_field("INV-0042"))

    # Analyze first to obtain a server-bound analysis_id, then explicitly record
    monkeypatch.setattr("app.main.extract_invoice", lambda _b, _m: first_invoice)
    analyze_resp = client.post(
        "/analyze",
        files={"file": ("first.pdf", VALID_PDF_BYTES, "application/pdf")},
    )
    assert analyze_resp.status_code == 200
    analysis_id = analyze_resp.json()["analysis_id"]

    rec_resp = client.post(
        "/records",
        files={"file": ("first.pdf", VALID_PDF_BYTES, "application/pdf")},
        data={
            "analysis_id": analysis_id,
            "invoice_json": json.dumps(first_invoice.model_dump(mode="json")),
        },
    )
    assert rec_resp.status_code == 201
    created = rec_resp.json()
    assert created["vendor_normalized"] == "abc supplies"
    assert created["invoice_number_normalized"] == "42"
    assert created["file_hash"] == compute_file_hash(VALID_PDF_BYTES)
    assert created["filename"] == "first.pdf"
    assert created["status"] == "REVIEWED"
    assert Decimal(created["total"]) == Decimal("60.00")

    history = client.get("/records").json()
    assert len(history) == 1
    assert history[0]["id"] == created["id"]

    # 1) EXACT_FILE duplicate -> DO_NOT_PAY_YET
    monkeypatch.setattr("app.main.extract_invoice", lambda _b, _m: _make_invoice())
    exact_resp = client.post(
        "/analyze",
        files={"file": ("reupload.pdf", VALID_PDF_BYTES, "application/pdf")},
    )
    assert exact_resp.status_code == 200
    assert exact_resp.json()["verdict"] == "DO_NOT_PAY_YET"
    dup0 = exact_resp.json()["duplicates"][0]
    assert dup0["match_type"] == "EXACT_FILE"
    assert dup0["matched_record"]["id"] == created["id"]
    assert dup0["matched_record"]["filename"] == "first.pdf"
    assert dup0["matched_record"]["currency"] == "GBP"
    assert Decimal(dup0["matched_record"]["total"]) == Decimal("60.00")

    # 2) SAME_VENDOR_INVOICE duplicate (different bytes) -> DO_NOT_PAY_YET
    same_vendor_inv = _make_invoice(vendor_name=_field("ABC Supplies"), invoice_number=_field("42"))
    monkeypatch.setattr("app.main.extract_invoice", lambda _b, _m: same_vendor_inv)
    same_resp = client.post(
        "/analyze",
        files={"file": ("scan2.pdf", OTHER_PDF_BYTES, "application/pdf")},
    )
    assert same_resp.status_code == 200
    assert same_resp.json()["verdict"] == "DO_NOT_PAY_YET"
    assert same_resp.json()["duplicates"][0]["match_type"] == "SAME_VENDOR_INVOICE"

    # 3) LIKELY_DUPLICATE (different invoice number, same vendor/date/total/currency) -> NEEDS_REVIEW
    likely_inv = _make_invoice(vendor_name=_field("ABC Supplies"), invoice_number=_field("INV-9999"))
    monkeypatch.setattr("app.main.extract_invoice", lambda _b, _m: likely_inv)
    likely_resp = client.post(
        "/analyze",
        files={"file": ("scan3.pdf", OTHER_PDF_BYTES, "application/pdf")},
    )
    assert likely_resp.status_code == 200
    assert likely_resp.json()["verdict"] == "NEEDS_REVIEW"
    assert likely_resp.json()["duplicates"][0]["match_type"] == "LIKELY_DUPLICATE"

    # 4) POSSIBLE_DUPLICATE (similar vendor > 0.85, same invoice number, different total) -> NEEDS_REVIEW
    possible_inv = _make_invoice(
        vendor_name=_field("ABC Suppliez"),
        invoice_number=_field("42"),
        line_items=[
            {
                "description": _field("Office paper", "row 1"),
                "quantity": _field("1", "row 1"),
                "unit_price": _money("70.00", "£70.00", "row 1"),
                "amount": _money("70.00", "£70.00", "row 1"),
            }
        ],
        subtotal=_money("70.00", "£70.00"),
        tax=_money("14.00", "£14.00"),
        total=_money("84.00", "£84.00"),
    )
    monkeypatch.setattr("app.main.extract_invoice", lambda _b, _m: possible_inv)
    possible_resp = client.post(
        "/analyze",
        files={"file": ("scan4.pdf", OTHER_PDF_BYTES, "application/pdf")},
    )
    assert possible_resp.status_code == 200
    assert possible_resp.json()["verdict"] == "NEEDS_REVIEW"
    assert possible_resp.json()["duplicates"][0]["match_type"] == "POSSIBLE_DUPLICATE"


def test_records_post_revalidates_and_rejects_tampered_or_invalid_inputs(
    isolated_client,
) -> None:
    client, db_path = isolated_client
    valid_inv = _make_invoice()
    valid_aid = save_pending_analysis(
        valid_inv, file_hash=compute_file_hash(VALID_PDF_BYTES), db_path=db_path
    )

    # Invalid file signature rejected
    bad_file = client.post(
        "/records",
        files={"file": ("fake.pdf", b"not a pdf", "application/pdf")},
        data={
            "analysis_id": valid_aid,
            "invoice_json": json.dumps(valid_inv.model_dump(mode="json")),
        },
    )
    assert bad_file.status_code == 415

    # Malformed invoice_json and invalid schema rejected with 422
    bad_json_resp = client.post(
        "/records",
        files={"file": ("valid.pdf", VALID_PDF_BYTES, "application/pdf")},
        data={"analysis_id": valid_aid, "invoice_json": "{not-valid-json"},
    )
    assert bad_json_resp.status_code == 422

    bad_schema_payload = valid_inv.model_dump(mode="json")
    bad_schema_payload["document_type"]["value"] = "not_a_valid_type"
    bad_schema_resp = client.post(
        "/records",
        files={"file": ("valid.pdf", VALID_PDF_BYTES, "application/pdf")},
        data={
            "analysis_id": valid_aid,
            "invoice_json": json.dumps(bad_schema_payload),
        },
    )
    assert bad_schema_resp.status_code == 422

    # Unquoted JSON decimal 60.05 is parsed via parse_float=Decimal and rejected against server analysis (400)
    decimal_tamper_payload = valid_inv.model_dump(mode="json")
    decimal_tamper_payload["total"]["value"] = 60.05
    decimal_tamper_resp = client.post(
        "/records",
        files={"file": ("valid.pdf", VALID_PDF_BYTES, "application/pdf")},
        data={
            "analysis_id": valid_aid,
            "invoice_json": json.dumps(decimal_tamper_payload),
        },
    )
    assert decimal_tamper_resp.status_code == 400

    # Extracted invoice failing deterministic validation (DO_NOT_PAY_YET) rejected even with valid analysis_id
    invalid_math = _make_invoice(total=_money("999.00", "£999.00"))
    invalid_aid = save_pending_analysis(
        invalid_math, file_hash=compute_file_hash(VALID_PDF_BYTES), db_path=db_path
    )
    invalid_resp = client.post(
        "/records",
        files={"file": ("valid.pdf", VALID_PDF_BYTES, "application/pdf")},
        data={
            "analysis_id": invalid_aid,
            "invoice_json": json.dumps(invalid_math.model_dump(mode="json")),
        },
    )
    assert invalid_resp.status_code == 400
    assert list_records(db_path) == []

    # NEEDS_REVIEW invoice (e.g. EUR currency) is allowed and recorded as REVIEWED_WITH_WARNINGS
    eur_invoice = _make_invoice(currency=_field("EUR", "currency line"))
    eur_aid = save_pending_analysis(
        eur_invoice, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path
    )
    eur_resp = client.post(
        "/records",
        files={"file": ("eur.pdf", OTHER_PDF_BYTES, "application/pdf")},
        data={
            "analysis_id": eur_aid,
            "invoice_json": json.dumps(eur_invoice.model_dump(mode="json")),
        },
    )
    assert eur_resp.status_code == 201
    assert eur_resp.json()["status"] == "REVIEWED_WITH_WARNINGS"


def test_records_post_blocks_confirmed_duplicates_with_409(isolated_client) -> None:
    client, db_path = isolated_client
    first_invoice = _make_invoice(
        vendor_name=_field("ABC Supplies Ltd"),
        invoice_number=_field("INV-0042"),
    )
    first_aid = save_pending_analysis(
        first_invoice, file_hash=compute_file_hash(VALID_PDF_BYTES), db_path=db_path
    )

    first_resp = client.post(
        "/records",
        files={"file": ("orig.pdf", VALID_PDF_BYTES, "application/pdf")},
        data={
            "analysis_id": first_aid,
            "invoice_json": json.dumps(first_invoice.model_dump(mode="json")),
        },
    )
    assert first_resp.status_code == 201

    # Fresh analysis_id for repeated exact same file bytes -> 409 Conflict (EXACT_FILE)
    exact_dup_aid = save_pending_analysis(
        first_invoice, file_hash=compute_file_hash(VALID_PDF_BYTES), db_path=db_path
    )
    exact_dup_resp = client.post(
        "/records",
        files={"file": ("orig_copy.pdf", VALID_PDF_BYTES, "application/pdf")},
        data={
            "analysis_id": exact_dup_aid,
            "invoice_json": json.dumps(first_invoice.model_dump(mode="json")),
        },
    )
    assert exact_dup_resp.status_code == 409
    assert "EXACT_FILE" in exact_dup_resp.json()["detail"]
    assert len(list_records(db_path)) == 1

    # Different bytes, same normalized vendor + invoice number -> 409 Conflict (SAME_VENDOR_INVOICE)
    same_vendor_num = _make_invoice(
        vendor_name=_field("ABC Supplies"),
        invoice_number=_field("42"),
    )
    same_vendor_aid = save_pending_analysis(
        same_vendor_num, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path
    )
    same_vendor_resp = client.post(
        "/records",
        files={"file": ("rescan.pdf", OTHER_PDF_BYTES, "application/pdf")},
        data={
            "analysis_id": same_vendor_aid,
            "invoice_json": json.dumps(same_vendor_num.model_dump(mode="json")),
        },
    )
    assert same_vendor_resp.status_code == 409
    assert "SAME_VENDOR_INVOICE" in same_vendor_resp.json()["detail"]
    assert len(list_records(db_path)) == 1

    # Likely duplicate (different invoice number, reviewed by human) is still permitted
    distinct_num = _make_invoice(
        vendor_name=_field("ABC Supplies"),
        invoice_number=_field("INV-0099"),
    )
    distinct_aid = save_pending_analysis(
        distinct_num, file_hash=compute_file_hash(OTHER_PDF_BYTES), db_path=db_path
    )
    distinct_resp = client.post(
        "/records",
        files={"file": ("distinct.pdf", OTHER_PDF_BYTES, "application/pdf")},
        data={
            "analysis_id": distinct_aid,
            "invoice_json": json.dumps(distinct_num.model_dump(mode="json")),
        },
    )
    assert distinct_resp.status_code == 201
    assert len(list_records(db_path)) == 2


def test_database_reset_restricted_to_development_mode(
    isolated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_path = isolated_client
    record_invoice(_make_invoice(), file_hash=compute_file_hash(VALID_PDF_BYTES), db_path=db_path)

    # Blocked when APP_ENV is unset or production
    monkeypatch.delenv("APP_ENV", raising=False)
    blocked_unset = client.post("/records/reset")
    assert blocked_unset.status_code == 403
    assert len(list_records(db_path)) == 1

    monkeypatch.setenv("APP_ENV", "production")
    blocked_prod = client.post("/records/reset")
    assert blocked_prod.status_code == 403
    assert len(list_records(db_path)) == 1

    # Allowed in development mode
    monkeypatch.setenv("APP_ENV", "development")
    allowed_dev = client.post("/records/reset")
    assert allowed_dev.status_code == 200
    assert allowed_dev.json() == {"status": "reset", "deleted_count": 1}
    assert list_records(db_path) == []
