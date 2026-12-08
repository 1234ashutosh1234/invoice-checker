"""Deterministic validation rules for extracted invoice data.

All checks here are pure Python using Decimal arithmetic and calendar dates.
No AI calls are made, and results represent an internal review recommendation
only—never an automatic approval or payment authorization.
"""

import calendar
from datetime import date
from decimal import Decimal
import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from app.models import DecimalField, ExtractedField, Invoice, MoneyField

MONEY_TOLERANCE = Decimal("0.01")
EXPECTED_CURRENCY = "GBP"
MAX_INVOICE_AGE_MONTHS = 12

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

CheckStatus = Literal["pass", "warn", "fail"]
Verdict = Literal["SAFE_TO_REVIEW_QUICKLY", "NEEDS_REVIEW", "DO_NOT_PAY_YET"]


class ValidationCheck(BaseModel):
    """Result of a single deterministic validation check."""

    field: str
    status: CheckStatus
    message: str


class ValidationResult(BaseModel):
    """Structured outcome of validating an extracted Invoice."""

    checks: list[ValidationCheck] = Field(default_factory=list)
    verdict: Verdict
    reasons: list[str] = Field(default_factory=list)


def _subtract_months(anchor: date, months: int) -> date:
    """Return the calendar date `months` earlier than `anchor`, clamping month-end days."""
    year = anchor.year - (months // 12)
    month = anchor.month - (months % 12)
    if month <= 0:
        month += 12
        year -= 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(anchor.day, last_day))


def _parse_iso_date(raw: Optional[str]) -> Optional[date]:
    """Parse a strict YYYY-MM-DD date string, returning None if invalid."""
    if not raw:
        return None
    cleaned = raw.strip()
    if not ISO_DATE_RE.fullmatch(cleaned):
        return None
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        return None


def _has_text(field_obj: ExtractedField[Any]) -> bool:
    return field_obj.value is not None and str(field_obj.value).strip() != ""


def validate_invoice(
    invoice: Invoice,
    reference_date: Optional[date] = None,
) -> ValidationResult:
    """Run deterministic validation checks on an extracted Invoice.

    Args:
        invoice: Extracted Invoice produced by the extractor (or tests).
        reference_date: Date used as "today" for age/future checks (defaults to today).

    Returns:
        ValidationResult containing individual checks, overall verdict, and reasons.
    """
    today = reference_date or date.today()
    checks: list[ValidationCheck] = []

    def add_check(field: str, status: CheckStatus, message: str) -> None:
        checks.append(ValidationCheck(field=field, status=status, message=message))

    # A. Required fields
    required_text_fields: list[tuple[str, str, ExtractedField[Any]]] = [
        ("vendor_name", "Vendor name", invoice.vendor_name),
        ("invoice_number", "Invoice number", invoice.invoice_number),
        ("invoice_date", "Invoice date", invoice.invoice_date),
        ("currency", "Currency", invoice.currency),
    ]
    for field_name, label, field_obj in required_text_fields:
        if _has_text(field_obj):
            add_check(field_name, "pass", f"{label} is present.")
        else:
            add_check(field_name, "fail", f"Missing required field: {label.lower()}.")

    if invoice.total.value is not None:
        add_check("total", "pass", "Total amount is present.")
    else:
        add_check("total", "fail", "Missing required field: total amount.")

    # J. Line items presence
    items = invoice.line_items or []
    if not items:
        add_check(
            "line_items",
            "warn",
            "No line items were extracted; verify invoice breakdown manually.",
        )
    else:
        add_check("line_items", "pass", f"{len(items)} line item(s) extracted.")

    # B. Line item arithmetic: quantity * unit_price == amount within tolerance
    for idx, item in enumerate(items):
        field_name = f"line_items[{idx}].amount"
        qty = item.quantity.value
        unit_price = item.unit_price.value
        amount = item.amount.value
        if qty is None or unit_price is None or amount is None:
            add_check(
                field_name,
                "warn",
                f"Line item {idx + 1} arithmetic cannot be checked because quantity, unit price, or amount is missing.",
            )
            continue

        expected_amount = qty * unit_price
        diff = abs(expected_amount - amount)
        if diff <= MONEY_TOLERANCE:
            add_check(
                field_name,
                "pass",
                f"Line item {idx + 1} arithmetic matches ({qty} × {unit_price} = {expected_amount}, printed {amount}).",
            )
        else:
            add_check(
                field_name,
                "fail",
                f"Line item {idx + 1} arithmetic mismatch: {qty} × {unit_price} = {expected_amount}, but printed amount is {amount} (difference {diff}).",
            )

    # C. Subtotal: sum of line item amounts == subtotal within tolerance
    subtotal_val = invoice.subtotal.value
    if not items:
        if subtotal_val is not None:
            add_check(
                "subtotal",
                "warn",
                "Cannot verify subtotal against line items because no line items were extracted.",
            )
        else:
            add_check(
                "subtotal",
                "warn",
                "Subtotal and line items are both missing; verify amounts manually.",
            )
    else:
        missing_item_amounts = [
            idx + 1 for idx, item in enumerate(items) if item.amount.value is None
        ]
        if subtotal_val is None or missing_item_amounts:
            add_check(
                "subtotal",
                "warn",
                "Cannot verify subtotal against line items because subtotal or one or more line item amounts are missing.",
            )
        else:
            line_sum = sum((item.amount.value for item in items if item.amount.value is not None), Decimal("0"))
            diff = abs(line_sum - subtotal_val)
            if diff <= MONEY_TOLERANCE:
                add_check(
                    "subtotal",
                    "pass",
                    f"Line item amounts sum ({line_sum}) matches subtotal ({subtotal_val}).",
                )
            else:
                add_check(
                    "subtotal",
                    "fail",
                    f"Subtotal mismatch: line items sum to {line_sum}, but printed subtotal is {subtotal_val} (difference {diff}).",
                )

    # D. Invoice total: subtotal + tax == total within tolerance
    tax_val = invoice.tax.value
    total_val = invoice.total.value
    if subtotal_val is None or tax_val is None or total_val is None:
        add_check(
            "total",
            "warn",
            "Cannot verify subtotal + tax = total because subtotal, tax, or total is missing.",
        )
    else:
        expected_total = subtotal_val + tax_val
        diff = abs(expected_total - total_val)
        if diff <= MONEY_TOLERANCE:
            add_check(
                "total",
                "pass",
                f"Subtotal ({subtotal_val}) + tax ({tax_val}) matches total ({total_val}).",
            )
        else:
            add_check(
                "total",
                "fail",
                (
                    f"Total mismatch: subtotal ({subtotal_val}) + tax ({tax_val}) = {expected_total}, "
                    f"but printed total is {total_val} (difference {diff}). "
                    "Check for arithmetic errors or unmodeled charges, discounts, or adjustments."
                ),
            )

    # E. Date checks
    parsed_invoice_date: Optional[date] = None
    if _has_text(invoice.invoice_date):
        parsed_invoice_date = _parse_iso_date(invoice.invoice_date.value)
        if parsed_invoice_date is None:
            add_check(
                "invoice_date",
                "fail",
                f"Invalid invoice date '{invoice.invoice_date.value}'; expected YYYY-MM-DD.",
            )
        elif parsed_invoice_date > today:
            add_check(
                "invoice_date",
                "fail",
                f"Invoice date ({parsed_invoice_date.isoformat()}) is in the future relative to {today.isoformat()}.",
            )
        else:
            age_cutoff = _subtract_months(today, MAX_INVOICE_AGE_MONTHS)
            if parsed_invoice_date < age_cutoff:
                add_check(
                    "invoice_date",
                    "warn",
                    f"Invoice date ({parsed_invoice_date.isoformat()}) is older than {MAX_INVOICE_AGE_MONTHS} months.",
                )
            else:
                add_check(
                    "invoice_date",
                    "pass",
                    f"Invoice date ({parsed_invoice_date.isoformat()}) is valid and within {MAX_INVOICE_AGE_MONTHS} months.",
                )

    if _has_text(invoice.due_date):
        parsed_due_date = _parse_iso_date(invoice.due_date.value)
        if parsed_due_date is None:
            add_check(
                "due_date",
                "fail",
                f"Invalid due date '{invoice.due_date.value}'; expected YYYY-MM-DD.",
            )
        elif parsed_invoice_date is not None and parsed_due_date < parsed_invoice_date:
            add_check(
                "due_date",
                "fail",
                f"Due date ({parsed_due_date.isoformat()}) is earlier than invoice date ({parsed_invoice_date.isoformat()}).",
            )
        else:
            add_check(
                "due_date",
                "pass",
                f"Due date ({parsed_due_date.isoformat()}) is valid.",
            )

    # F. Currency check (no conversion)
    if _has_text(invoice.currency):
        normalized_currency = str(invoice.currency.value).strip().upper()
        if normalized_currency == EXPECTED_CURRENCY:
            add_check("currency", "pass", f"Currency matches expected {EXPECTED_CURRENCY}.")
        else:
            add_check(
                "currency",
                "warn",
                f"Currency is '{normalized_currency}' instead of {EXPECTED_CURRENCY}; no currency conversion is performed.",
            )

    # G. Document type check
    doc_type = invoice.document_type.value
    if doc_type == "invoice":
        add_check("document_type", "pass", "Document is classified as a standard invoice.")
    elif doc_type == "credit_note":
        add_check(
            "document_type",
            "warn",
            "Document is a credit note, not a normal payable invoice.",
        )
    elif doc_type == "other":
        add_check(
            "document_type",
            "fail",
            "Document type is 'other', not a payable invoice.",
        )
    else:
        add_check(
            "document_type",
            "warn",
            "Document type is missing; confirm this document is a payable invoice.",
        )

    # H. Confidence & extraction metadata checks (read-only: never upgrade confidence)
    inspected_fields: list[tuple[str, ExtractedField[Any] | DecimalField]] = [
        ("vendor_name", invoice.vendor_name),
        ("vendor_address", invoice.vendor_address),
        ("invoice_number", invoice.invoice_number),
        ("invoice_date", invoice.invoice_date),
        ("due_date", invoice.due_date),
        ("currency", invoice.currency),
        ("purchase_order", invoice.purchase_order),
        ("subtotal", invoice.subtotal),
        ("tax", invoice.tax),
        ("total", invoice.total),
        ("document_type", invoice.document_type),
    ]
    for idx, item in enumerate(items):
        inspected_fields.extend(
            [
                (f"line_items[{idx}].description", item.description),
                (f"line_items[{idx}].quantity", item.quantity),
                (f"line_items[{idx}].unit_price", item.unit_price),
                (f"line_items[{idx}].amount", item.amount),
            ]
        )

    for field_path, field_obj in inspected_fields:
        has_populated_value = field_obj.value is not None or (
            isinstance(field_obj, MoneyField) and field_obj.raw_text is not None
        )
        if not has_populated_value:
            continue

        if field_obj.confidence == "low":
            add_check(
                field_path,
                "warn",
                f"Low extraction confidence on {field_path}; check against the original document.",
            )

        if not field_obj.source_note or field_obj.confidence is None:
            add_check(
                field_path,
                "warn",
                f"Missing extraction metadata (source_note or confidence) on populated field {field_path}.",
            )

    for flag in invoice.review_flags:
        add_check("review_flags", "warn", flag)

    # I. Negative or zero totals
    if total_val is not None:
        if total_val < Decimal("0"):
            add_check(
                "total",
                "warn",
                f"Invoice total ({total_val}) is negative; confirm whether this is a credit or refund.",
            )
        elif total_val == Decimal("0"):
            add_check(
                "total",
                "warn",
                "Invoice total is zero (0.00); confirm whether any payment action is needed.",
            )
        else:
            add_check("total", "pass", f"Invoice total ({total_val}) is positive.")

    # Verdict decision logic
    has_fail = any(check.status == "fail" for check in checks)
    has_warn = any(check.status == "warn" for check in checks) or bool(invoice.review_flags)

    if has_fail:
        verdict: Verdict = "DO_NOT_PAY_YET"
    elif has_warn:
        verdict = "NEEDS_REVIEW"
    else:
        verdict = "SAFE_TO_REVIEW_QUICKLY"

    # Build deduplicated reasons ordered with failures first, then warnings.
    reasons: list[str] = []
    seen_reasons: set[str] = set()
    for target_status in ("fail", "warn"):
        for check in checks:
            if check.status == target_status and check.message not in seen_reasons:
                seen_reasons.add(check.message)
                reasons.append(check.message)

    return ValidationResult(checks=checks, verdict=verdict, reasons=reasons)
