"""Comprehensive unit tests for deterministic invoice validation in app/validator.py."""

from datetime import date
from decimal import Decimal
from typing import Any

from app.models import Invoice
from app.validator import (
    EXPECTED_CURRENCY,
    MAX_INVOICE_AGE_MONTHS,
    MONEY_TOLERANCE,
    ValidationResult,
    validate_invoice,
)

REFERENCE_DATE = date(2026, 12, 9)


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


def _make_valid_invoice(**overrides: Any) -> Invoice:
    payload: dict[str, Any] = {
        "vendor_name": _field("ABC Office Supplies Ltd", "top-left header"),
        "vendor_address": _field("10 High Street", "below vendor name"),
        "invoice_number": _field("INV-DEMO-001", "top-right header"),
        "invoice_date": _field("2026-12-01", "top-right header"),
        "due_date": _field("2026-12-31", "top-right header"),
        "currency": _field("GBP", "currency line"),
        "purchase_order": _field(None, None, None),
        "line_items": [
            {
                "description": _field("Office paper", "row 1 description"),
                "quantity": _field("2", "row 1 qty"),
                "unit_price": _money("25.00", "£25.00", "row 1 unit price"),
                "amount": _money("50.00", "£50.00", "row 1 amount"),
            },
            {
                "description": _field("Printer supplies", "row 2 description"),
                "quantity": _field("1", "row 2 qty"),
                "unit_price": _money("30.00", "£30.00", "row 2 unit price"),
                "amount": _money("30.00", "£30.00", "row 2 amount"),
            },
        ],
        "subtotal": _money("80.00", "£80.00", "totals summary"),
        "tax": _money("16.00", "£16.00", "totals summary"),
        "total": _money("96.00", "£96.00", "totals summary"),
        "document_type": _field("invoice", "document title"),
    }
    payload.update(overrides)
    return Invoice.model_validate(payload)


def test_constants_match_expected_configuration() -> None:
    assert MONEY_TOLERANCE == Decimal("0.01")
    assert EXPECTED_CURRENCY == "GBP"
    assert MAX_INVOICE_AGE_MONTHS == 12


def test_1_fully_valid_invoice() -> None:
    invoice = _make_valid_invoice()
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert isinstance(result, ValidationResult)
    assert result.verdict == "SAFE_TO_REVIEW_QUICKLY"
    assert result.reasons == []
    assert all(check.status == "pass" for check in result.checks)


def test_2_missing_vendor() -> None:
    invoice = _make_valid_invoice(vendor_name=_field(None, None, None))
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "vendor_name" and c.status == "fail" for c in result.checks)


def test_3_missing_invoice_number() -> None:
    invoice = _make_valid_invoice(invoice_number=_field("", None, None))
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "invoice_number" and c.status == "fail" for c in result.checks)


def test_4_missing_currency() -> None:
    invoice = _make_valid_invoice(currency=_field(None, None, None))
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "currency" and c.status == "fail" for c in result.checks)


def test_5_missing_total() -> None:
    invoice = _make_valid_invoice(total=_money(None, None, None, None))
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "total" and c.status == "fail" for c in result.checks)


def test_6_quantity_times_unit_price_mismatch() -> None:
    invoice = _make_valid_invoice(
        line_items=[
            {
                "description": _field("Office paper", "row 1"),
                "quantity": _field("2", "row 1"),
                "unit_price": _money("25.00", "£25.00", "row 1"),
                "amount": _money("60.00", "£60.00", "row 1"),
            }
        ],
        subtotal=_money("60.00", "£60.00"),
        tax=_money("0.00", "£0.00"),
        total=_money("60.00", "£60.00"),
    )
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "line_items[0].amount" and c.status == "fail" for c in result.checks)


def test_7_subtotal_mismatch() -> None:
    invoice = _make_valid_invoice(
        subtotal=_money("85.00", "£85.00"),
        tax=_money("16.00", "£16.00"),
        total=_money("101.00", "£101.00"),
    )
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "subtotal" and c.status == "fail" for c in result.checks)


def test_8_total_mismatch() -> None:
    invoice = _make_valid_invoice(total=_money("100.00", "£100.00"))
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "total" and c.status == "fail" for c in result.checks)


def test_9_decimal_arithmetic_33_33_times_3() -> None:
    invoice = _make_valid_invoice(
        line_items=[
            {
                "description": _field("Maintenance retainer", "row 1"),
                "quantity": _field("3", "row 1"),
                "unit_price": _money("33.33", "£33.33", "row 1"),
                "amount": _money("99.99", "£99.99", "row 1"),
            }
        ],
        subtotal=_money("99.99", "£99.99"),
        tax=_money("0.00", "£0.00"),
        total=_money("99.99", "£99.99"),
    )
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "SAFE_TO_REVIEW_QUICKLY"
    assert any(c.field == "line_items[0].amount" and c.status == "pass" for c in result.checks)


def test_10_future_and_invalid_invoice_date() -> None:
    future_invoice = _make_valid_invoice(
        invoice_date=_field("2026-12-10", "header"),
        due_date=_field("2026-12-31", "header"),
    )
    future_result = validate_invoice(future_invoice, reference_date=REFERENCE_DATE)
    assert future_result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "invoice_date" and c.status == "fail" for c in future_result.checks)

    invalid_date_invoice = _make_valid_invoice(invoice_date=_field("2026-02-30", "header"))
    invalid_result = validate_invoice(invalid_date_invoice, reference_date=REFERENCE_DATE)
    assert invalid_result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "invoice_date" and c.status == "fail" for c in invalid_result.checks)


def test_11_invoice_older_than_12_months_and_exact_boundary() -> None:
    stale_invoice = _make_valid_invoice(
        invoice_date=_field("2025-12-08", "header"),
        due_date=_field("2026-01-08", "header"),
    )
    stale_result = validate_invoice(stale_invoice, reference_date=REFERENCE_DATE)
    assert stale_result.verdict == "NEEDS_REVIEW"
    assert any(c.field == "invoice_date" and c.status == "warn" for c in stale_result.checks)

    boundary_invoice = _make_valid_invoice(
        invoice_date=_field("2025-12-09", "header"),
        due_date=_field("2026-01-09", "header"),
    )
    boundary_result = validate_invoice(boundary_invoice, reference_date=REFERENCE_DATE)
    assert boundary_result.verdict == "SAFE_TO_REVIEW_QUICKLY"
    assert any(c.field == "invoice_date" and c.status == "pass" for c in boundary_result.checks)


def test_12_due_date_before_invoice_date_and_valid_due_date() -> None:
    bad_due = _make_valid_invoice(
        invoice_date=_field("2026-12-01", "header"),
        due_date=_field("2026-11-30", "header"),
    )
    bad_result = validate_invoice(bad_due, reference_date=REFERENCE_DATE)
    assert bad_result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "due_date" and c.status == "fail" for c in bad_result.checks)

    same_day_due = _make_valid_invoice(
        invoice_date=_field("2026-12-01", "header"),
        due_date=_field("2026-12-01", "header"),
    )
    ok_result = validate_invoice(same_day_due, reference_date=REFERENCE_DATE)
    assert ok_result.verdict == "SAFE_TO_REVIEW_QUICKLY"


def test_13_eur_invoice_warns_without_conversion() -> None:
    invoice = _make_valid_invoice(currency=_field("EUR", "header"))
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "NEEDS_REVIEW"
    assert any(
        c.field == "currency" and c.status == "warn" and "EUR" in c.message
        for c in result.checks
    )


def test_14_credit_note_warns() -> None:
    invoice = _make_valid_invoice(document_type=_field("credit_note", "title"))
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "NEEDS_REVIEW"
    assert any(c.field == "document_type" and c.status == "warn" for c in result.checks)


def test_15_other_and_missing_document_type() -> None:
    other_doc = _make_valid_invoice(document_type=_field("other", "title"))
    other_result = validate_invoice(other_doc, reference_date=REFERENCE_DATE)
    assert other_result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "document_type" and c.status == "fail" for c in other_result.checks)

    missing_doc = _make_valid_invoice(document_type=_field(None, None, None))
    missing_result = validate_invoice(missing_doc, reference_date=REFERENCE_DATE)
    assert missing_result.verdict == "NEEDS_REVIEW"
    assert any(c.field == "document_type" and c.status == "warn" for c in missing_result.checks)


def test_16_low_confidence_field_warns_and_never_upgrades() -> None:
    invoice = _make_valid_invoice(invoice_number=_field("INV-DEMO-001", "blurry scan", "low"))
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "NEEDS_REVIEW"
    assert invoice.invoice_number.confidence == "low"
    assert any(c.field == "invoice_number" and c.status == "warn" for c in result.checks)


def test_17_missing_extraction_metadata_warns() -> None:
    invoice = _make_valid_invoice(vendor_name=_field("ABC Office Supplies Ltd", None, None))
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "NEEDS_REVIEW"
    assert invoice.vendor_name.confidence is None
    assert any(c.field == "vendor_name" and c.status == "warn" for c in result.checks)


def test_18_negative_total_warns() -> None:
    invoice = _make_valid_invoice(
        line_items=[
            {
                "description": _field("Returned supplies", "row 1"),
                "quantity": _field("1", "row 1"),
                "unit_price": _money("-50.00", "-£50.00", "row 1"),
                "amount": _money("-50.00", "-£50.00", "row 1"),
            }
        ],
        subtotal=_money("-50.00", "-£50.00"),
        tax=_money("-10.00", "-£10.00"),
        total=_money("-60.00", "-£60.00"),
    )
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "NEEDS_REVIEW"
    assert any(
        c.field == "total" and c.status == "warn" and "negative" in c.message.lower()
        for c in result.checks
    )


def test_19_zero_total_warns() -> None:
    invoice = _make_valid_invoice(
        line_items=[
            {
                "description": _field("Warranty replacement", "row 1"),
                "quantity": _field("1", "row 1"),
                "unit_price": _money("0.00", "£0.00", "row 1"),
                "amount": _money("0.00", "£0.00", "row 1"),
            }
        ],
        subtotal=_money("0.00", "£0.00"),
        tax=_money("0.00", "£0.00"),
        total=_money("0.00", "£0.00"),
    )
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "NEEDS_REVIEW"
    assert any(
        c.field == "total" and c.status == "warn" and "zero" in c.message.lower()
        for c in result.checks
    )


def test_20_missing_line_items_warns_and_does_not_silently_pass_subtotal() -> None:
    invoice = _make_valid_invoice(line_items=None)
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "NEEDS_REVIEW"
    assert any(c.field == "line_items" and c.status == "warn" for c in result.checks)
    assert any(c.field == "subtotal" and c.status == "warn" for c in result.checks)


def test_21_existing_extraction_review_flags_surfaced_as_warnings() -> None:
    invoice = _make_valid_invoice()
    invoice.review_flags.append("unit_price: raw_text had suspicious formatting")
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "NEEDS_REVIEW"
    assert any(
        c.field == "review_flags"
        and c.status == "warn"
        and "unit_price: raw_text had suspicious formatting" in c.message
        for c in result.checks
    )


def test_22_missing_calculation_inputs_warn_rather_than_silently_passing() -> None:
    invoice = _make_valid_invoice(
        line_items=[
            {
                "description": _field("Consultancy fee", "row 1"),
                "quantity": _field(None, None, None),
                "unit_price": _money(None, None, None, None),
                "amount": _money("80.00", "£80.00", "row 1"),
            }
        ],
        subtotal=_money("80.00", "£80.00"),
        tax=_money(None, None, None, None),
        total=_money("80.00", "£80.00"),
    )
    result = validate_invoice(invoice, reference_date=REFERENCE_DATE)

    assert result.verdict == "NEEDS_REVIEW"
    assert any(c.field == "line_items[0].amount" and c.status == "warn" for c in result.checks)
    assert any(c.field == "total" and c.status == "warn" for c in result.checks)


def test_23_boundary_tolerance_of_exactly_0_01() -> None:
    # 0.01 difference passes on line item, subtotal, and total.
    within_tolerance = _make_valid_invoice(
        line_items=[
            {
                "description": _field("Rounded item", "row 1"),
                "quantity": _field("3", "row 1"),
                "unit_price": _money("33.33", "£33.33", "row 1"),
                "amount": _money("100.00", "£100.00", "row 1"),  # 99.99 vs 100.00 -> 0.01
            }
        ],
        subtotal=_money("100.01", "£100.01"),  # 100.00 vs 100.01 -> 0.01
        tax=_money("20.00", "£20.00"),
        total=_money("120.00", "£120.00"),  # 120.01 vs 120.00 -> 0.01
    )
    pass_result = validate_invoice(within_tolerance, reference_date=REFERENCE_DATE)
    assert pass_result.verdict == "SAFE_TO_REVIEW_QUICKLY"

    # 0.02 difference fails on line item, subtotal, and total.
    outside_tolerance = _make_valid_invoice(
        line_items=[
            {
                "description": _field("Rounded item", "row 1"),
                "quantity": _field("3", "row 1"),
                "unit_price": _money("33.33", "£33.33", "row 1"),
                "amount": _money("100.01", "£100.01", "row 1"),  # 99.99 vs 100.01 -> 0.02
            }
        ],
        subtotal=_money("100.03", "£100.03"),  # 100.01 vs 100.03 -> 0.02
        tax=_money("20.00", "£20.00"),
        total=_money("120.05", "£120.05"),  # 120.03 vs 120.05 -> 0.02
    )
    fail_result = validate_invoice(outside_tolerance, reference_date=REFERENCE_DATE)
    assert fail_result.verdict == "DO_NOT_PAY_YET"
    assert any(c.field == "line_items[0].amount" and c.status == "fail" for c in fail_result.checks)
    assert any(c.field == "subtotal" and c.status == "fail" for c in fail_result.checks)
    assert any(c.field == "total" and c.status == "fail" for c in fail_result.checks)
