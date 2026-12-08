"""Unit tests for Pydantic models in app/models.py."""

from decimal import Decimal
import json

from pydantic import ValidationError
import pytest

from app.models import DecimalField, ExtractedField, Invoice, LineItem, MoneyField


def test_decimal_field_parses_strings_ints_and_decimals() -> None:
    assert DecimalField(value="1250.50").value == Decimal("1250.50")
    assert DecimalField(value=" 19.99 ").value == Decimal("19.99")
    assert DecimalField(value="-45.00").value == Decimal("-45.00")
    assert DecimalField(value=3).value == Decimal("3")
    assert DecimalField(value=Decimal("0.01")).value == Decimal("0.01")
    assert DecimalField(value="   ").value is None
    assert DecimalField(value=None).value is None


def test_decimal_field_rejects_invalid_strings() -> None:
    with pytest.raises(ValidationError):
        DecimalField(value="not-a-number")


def test_monetary_and_decimal_fields_reject_floats() -> None:
    with pytest.raises(ValidationError, match="Float values are not permitted"):
        MoneyField(value=12.34)

    with pytest.raises(ValidationError, match="Float values are not permitted"):
        DecimalField(value=1.5)

    with pytest.raises(ValidationError, match="Float values are not permitted"):
        Invoice.model_validate({"total": {"value": 99.95}})

    with pytest.raises(ValidationError, match="Float values are not permitted"):
        LineItem.model_validate({"unit_price": {"value": 10.25}})


def test_decimal_precision_preserved_via_json_parse_float() -> None:
    raw_json = json.dumps(
        {
            "subtotal": {"value": 12345678901234.56, "raw_text": "$12,345,678,901,234.56"},
            "tax": {"value": "0.10", "raw_text": "$0.10"},
            "total": {"value": "12345678901234.66", "raw_text": "$12,345,678,901,234.66"},
        }
    )
    parsed = json.loads(raw_json, parse_float=Decimal)
    invoice = Invoice.model_validate(parsed)

    assert isinstance(invoice.subtotal.value, Decimal)
    assert invoice.subtotal.value == Decimal("12345678901234.56")
    assert invoice.tax.value == Decimal("0.10")
    assert invoice.total.value == Decimal("12345678901234.66")


def test_null_normalization_on_invoice_and_line_items() -> None:
    invoice = Invoice.model_validate(
        {
            "vendor_name": None,
            "due_date": None,
            "total": None,
            "line_items": [
                {
                    "description": None,
                    "quantity": None,
                    "unit_price": None,
                    "amount": None,
                }
            ],
        }
    )

    assert isinstance(invoice.vendor_name, ExtractedField)
    assert invoice.vendor_name.value is None
    assert invoice.vendor_name.source_note is None
    assert invoice.vendor_name.confidence is None

    assert isinstance(invoice.total, MoneyField)
    assert invoice.total.value is None
    assert invoice.total.raw_text is None
    assert invoice.total.source_note is None
    assert invoice.total.confidence is None

    assert invoice.line_items is not None
    item = invoice.line_items[0]
    assert item.description.value is None
    assert item.quantity.value is None
    assert item.unit_price.value is None
    assert item.unit_price.raw_text is None
    assert item.amount.value is None


def test_raw_text_preservation_on_money_field() -> None:
    credit_total = MoneyField(
        value="-45.00",
        raw_text="(£45.00)",
        source_note="Totals summary box",
        confidence="high",
    )

    assert credit_total.value == Decimal("-45.00")
    assert credit_total.raw_text == "(£45.00)"
    assert credit_total.source_note == "Totals summary box"
    assert credit_total.confidence == "high"


def test_all_invoice_fields_optional_and_enum_values_validated() -> None:
    empty_invoice = Invoice()
    dumped = empty_invoice.model_dump(mode="json")

    assert empty_invoice.line_items is None
    assert dumped["vendor_name"] == {"value": None, "source_note": None, "confidence": None}
    assert dumped["total"] == {
        "value": None,
        "source_note": None,
        "confidence": None,
        "raw_text": None,
    }
    assert dumped["document_type"] == {"value": None, "source_note": None, "confidence": None}

    with pytest.raises(ValidationError):
        Invoice.model_validate({"document_type": {"value": "receipt"}})

    with pytest.raises(ValidationError):
        Invoice.model_validate({"vendor_name": {"value": "Acme", "confidence": "certain"}})


def test_schema_marks_metadata_and_raw_text_as_required() -> None:
    schema = Invoice.model_json_schema()
    defs = schema["$defs"]

    assert set(defs["MoneyField"]["required"]) >= {
        "value",
        "raw_text",
        "source_note",
        "confidence",
    }
    assert set(defs["DecimalField"]["required"]) >= {
        "value",
        "source_note",
        "confidence",
    }
    assert set(defs["ExtractedField_str_"]["required"]) >= {
        "value",
        "source_note",
        "confidence",
    }
    assert set(defs["LineItem"]["required"]) == {
        "description",
        "quantity",
        "unit_price",
        "amount",
    }


def test_missing_metadata_flags_human_review_without_fabricating_values() -> None:
    invoice = Invoice.model_validate(
        {
            "vendor_name": {
                "value": "ABC Office Supplies Ltd",
                "source_note": "top-left header",
                "confidence": "high",
            },
            "due_date": {
                "value": None,
                "source_note": None,
                "confidence": None,
            },
            "subtotal": {
                "value": "80.00",
                "raw_text": "£80.00",
                "source_note": None,
                "confidence": None,
            },
            "total": {
                "value": "96.00",
                "raw_text": None,
                "source_note": "   ",
                "confidence": "high",
            },
        }
    )

    # Never fabricate missing source_note or confidence values.
    assert invoice.subtotal.source_note is None
    assert invoice.subtotal.confidence is None
    # Never silently keep high confidence when metadata/raw_text is missing.
    assert invoice.total.source_note is None
    assert invoice.total.confidence == "low"

    assert any("subtotal: missing source_note" in flag for flag in invoice.review_flags)
    assert any("subtotal: missing confidence" in flag for flag in invoice.review_flags)
    assert any("total: missing source_note" in flag for flag in invoice.review_flags)
    assert any("total: missing raw_text" in flag for flag in invoice.review_flags)
    assert not any("due_date" in flag for flag in invoice.review_flags)
    assert not any("vendor_name" in flag for flag in invoice.review_flags)


def test_malformed_raw_text_sanitized_and_flagged_for_review() -> None:
    invoice = Invoice.model_validate(
        {
            "line_items": [
                {
                    "description": {
                        "value": "Office paper",
                        "source_note": "row 1",
                        "confidence": "high",
                    },
                    "quantity": {
                        "value": "2",
                        "source_note": "row 1",
                        "confidence": "high",
                    },
                    "unit_price": {
                        "value": "25.00",
                        "raw_text": "£25.00”, ",
                        "source_note": "line items row 1, unit price",
                        "confidence": "high",
                    },
                    "amount": {
                        "value": "50.00",
                        "raw_text": '” , ',
                        "source_note": "line items row 1, amount",
                        "confidence": "high",
                    },
                }
            ]
        }
    )

    assert invoice.line_items is not None
    unit_price = invoice.line_items[0].unit_price
    amount = invoice.line_items[0].amount

    assert unit_price.raw_text == "£25.00"
    assert unit_price.confidence == "low"
    assert amount.raw_text is None
    assert amount.confidence == "low"
    assert any("line_items[0].unit_price" in flag for flag in invoice.review_flags)
    assert any("line_items[0].amount" in flag for flag in invoice.review_flags)
