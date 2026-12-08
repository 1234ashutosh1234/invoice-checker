"""Pydantic data models for the City Council Invoice Checker."""

from decimal import Decimal, InvalidOperation
from typing import Any, Generic, Literal, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

T = TypeVar("T")

ConfidenceLevel = Literal["high", "medium", "low"]
DocumentType = Literal["invoice", "credit_note", "other"]


def _normalize_optional_text(value: Any) -> Any:
    """Convert blank strings or literal 'null' strings to None."""
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped.lower() == "null":
            return None
        return stripped
    return value


class HealthResponse(BaseModel):
    """Response returned by the /health endpoint."""

    status: str


class ExtractedField(BaseModel, Generic[T]):
    """Wrapper for a single extracted field with provenance and advisory confidence."""

    model_config = ConfigDict(
        json_schema_extra={"required": ["value", "source_note", "confidence"]}
    )

    value: Optional[T] = Field(
        default=None,
        description="Extracted value as printed, or null if absent or unreadable.",
    )
    source_note: Optional[str] = Field(
        default=None,
        description="Required short note describing where on the page the value was found, or null if absent.",
    )
    confidence: Optional[ConfidenceLevel] = Field(
        default=None,
        description="Required advisory legibility confidence (high, medium, or low), or null if absent.",
    )

    @model_validator(mode="before")
    @classmethod
    def _coerce_none_to_empty(cls, data: Any) -> Any:
        # If the model returns bare null for the field object, normalize it
        # so every field consistently carries value, source_note, and confidence.
        if data is None:
            return {}
        return data

    @field_validator("value", mode="before")
    @classmethod
    def _normalize_value(cls, raw: Any) -> Any:
        return _normalize_optional_text(raw)

    @field_validator("source_note", mode="before")
    @classmethod
    def _normalize_source_note(cls, raw: Any) -> Any:
        return _normalize_optional_text(raw)


class DecimalField(BaseModel):
    """Extracted numeric field stored as Decimal without intermediate float conversion."""

    model_config = ConfigDict(
        json_schema_extra={"required": ["value", "source_note", "confidence"]}
    )

    value: Optional[Decimal] = Field(
        default=None,
        description="Numeric value represented as a decimal string (e.g. '12.50'), or null.",
    )
    source_note: Optional[str] = Field(
        default=None,
        description="Required short note describing where on the page the value was found, or null if absent.",
    )
    confidence: Optional[ConfidenceLevel] = Field(
        default=None,
        description="Required advisory legibility confidence (high, medium, or low), or null if absent.",
    )

    @model_validator(mode="before")
    @classmethod
    def _coerce_none_to_empty(cls, data: Any) -> Any:
        if data is None:
            return {}
        return data

    @field_validator("value", mode="before")
    @classmethod
    def _normalize_value(cls, raw: Any) -> Any:
        return _normalize_optional_text(raw)

    @field_validator("source_note", mode="before")
    @classmethod
    def _normalize_source_note(cls, raw: Any) -> Any:
        return _normalize_optional_text(raw)

    @field_validator("value", mode="before")
    @classmethod
    def _parse_decimal_strict(cls, raw: Any) -> Optional[Decimal]:
        if raw is None:
            return None
        if isinstance(raw, float):
            raise ValueError(
                "Float values are not permitted for Decimal fields; pass str, int, or Decimal."
            )
        parsed: Optional[Decimal] = None
        if isinstance(raw, Decimal):
            parsed = raw
        elif isinstance(raw, (int, str)):
            text = str(raw).strip()
            if not text or text.lower() == "null":
                return None
            try:
                parsed = Decimal(text)
            except InvalidOperation as exc:
                raise ValueError(f"Invalid decimal value: {raw!r}") from exc
        else:
            raise ValueError(f"Unsupported type for Decimal field: {type(raw).__name__}")

        if not parsed.is_finite():
            raise ValueError("Non-finite decimal values (NaN, Infinity) are not permitted.")
        exponent = parsed.as_tuple().exponent
        if isinstance(exponent, int) and abs(exponent) > 12:
            raise ValueError("Decimal value exceeds allowed scale limit.")
        if parsed != 0 and parsed.adjusted() > 18:
            raise ValueError("Decimal value exceeds allowed magnitude limit.")
        return parsed


class MoneyField(DecimalField):
    """Monetary field preserving both the parsed Decimal and the raw printed text."""

    model_config = ConfigDict(
        json_schema_extra={
            "required": ["value", "raw_text", "source_note", "confidence"]
        }
    )

    raw_text: Optional[str] = Field(
        default=None,
        description=(
            "Exact printed monetary amount as shown on the document (e.g. £25.00 or $1,250.00), "
            "excluding surrounding quotation marks or trailing punctuation, or null if absent."
        ),
    )
    _raw_text_issue: Optional[str] = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _sanitize_and_check_raw_text(self) -> "MoneyField":
        if self.raw_text is None:
            self._raw_text_issue = None
            return self

        original = self.raw_text.strip()
        if not original:
            self.raw_text = None
            self._raw_text_issue = None
            return self

        # Strip stray outer quotes and trailing delimiter punctuation (e.g. '£25.00”, ')
        # without stripping valid negative accounting parentheses like '(£45.00)'.
        cleaned = original
        outer_quotes = "\"'“”‘’"
        trailing_junk = "\"'“”‘’,;:"
        while cleaned:
            next_cleaned = cleaned.strip()
            if next_cleaned and next_cleaned[0] in outer_quotes:
                next_cleaned = next_cleaned[1:]
            if next_cleaned and next_cleaned[-1] in trailing_junk:
                next_cleaned = next_cleaned[:-1]
            next_cleaned = next_cleaned.strip()
            if next_cleaned == cleaned:
                break
            cleaned = next_cleaned

        had_malformed_punctuation = cleaned != original

        # If nothing numeric remains or unescaped quotes remain inside, raw_text is unreliable.
        if (
            not cleaned
            or not any(ch.isdigit() for ch in cleaned)
            or any(q in cleaned for q in "\"“”")
        ):
            self.raw_text = None
            self._raw_text_issue = "raw_text could not be reliably parsed"
            return self

        self.raw_text = cleaned
        if had_malformed_punctuation:
            self._raw_text_issue = "raw_text contained malformed punctuation and was cleaned"
        else:
            self._raw_text_issue = None
        return self


class LineItem(BaseModel):
    """A single line item extracted from an invoice or credit note."""

    model_config = ConfigDict(
        json_schema_extra={
            "required": ["description", "quantity", "unit_price", "amount"]
        }
    )

    description: ExtractedField[str] = Field(default_factory=ExtractedField)
    quantity: DecimalField = Field(default_factory=DecimalField)
    unit_price: MoneyField = Field(default_factory=MoneyField)
    amount: MoneyField = Field(default_factory=MoneyField)


class Invoice(BaseModel):
    """Structured invoice data extracted by AI before deterministic validation."""

    model_config = ConfigDict(
        json_schema_extra={
            "required": [
                "vendor_name",
                "vendor_address",
                "invoice_number",
                "invoice_date",
                "due_date",
                "currency",
                "purchase_order",
                "line_items",
                "subtotal",
                "tax",
                "total",
                "document_type",
            ]
        }
    )

    vendor_name: ExtractedField[str] = Field(default_factory=ExtractedField)
    vendor_address: ExtractedField[str] = Field(default_factory=ExtractedField)
    invoice_number: ExtractedField[str] = Field(default_factory=ExtractedField)
    invoice_date: ExtractedField[str] = Field(default_factory=ExtractedField)
    due_date: ExtractedField[str] = Field(default_factory=ExtractedField)
    currency: ExtractedField[str] = Field(default_factory=ExtractedField)
    purchase_order: ExtractedField[str] = Field(default_factory=ExtractedField)
    line_items: Optional[list[LineItem]] = Field(
        default=None,
        description="List of printed line items, or null if absent.",
    )
    subtotal: MoneyField = Field(default_factory=MoneyField)
    tax: MoneyField = Field(default_factory=MoneyField)
    total: MoneyField = Field(default_factory=MoneyField)
    document_type: ExtractedField[DocumentType] = Field(default_factory=ExtractedField)
    review_flags: list[str] = Field(
        default_factory=list,
        description="Deterministic flags for fields needing human review due to missing metadata or unreliable raw_text.",
    )

    @model_validator(mode="after")
    def _audit_extraction_metadata(self) -> "Invoice":
        """Flag extracted fields whose metadata or raw_text is missing or unreliable."""
        flags: list[str] = []

        def audit_field(field_path: str, field_obj: ExtractedField[Any] | DecimalField) -> None:
            field_flagged = False

            if isinstance(field_obj, MoneyField) and field_obj._raw_text_issue:
                flags.append(
                    f"{field_path}: {field_obj._raw_text_issue} (needs human review)"
                )
                field_flagged = True

            if field_obj.value is not None:
                if not field_obj.source_note:
                    flags.append(
                        f"{field_path}: missing source_note (needs human review)"
                    )
                    field_flagged = True
                if field_obj.confidence is None:
                    flags.append(
                        f"{field_path}: missing confidence (needs human review)"
                    )
                    field_flagged = True
                if (
                    isinstance(field_obj, MoneyField)
                    and field_obj.raw_text is None
                    and not field_obj._raw_text_issue
                ):
                    flags.append(
                        f"{field_path}: missing raw_text (needs human review)"
                    )
                    field_flagged = True

            # Never silently claim high confidence if metadata or raw_text is unreliable.
            if field_flagged and field_obj.confidence == "high":
                field_obj.confidence = "low"

        scalar_fields: list[tuple[str, ExtractedField[Any] | DecimalField]] = [
            ("vendor_name", self.vendor_name),
            ("vendor_address", self.vendor_address),
            ("invoice_number", self.invoice_number),
            ("invoice_date", self.invoice_date),
            ("due_date", self.due_date),
            ("currency", self.currency),
            ("purchase_order", self.purchase_order),
            ("subtotal", self.subtotal),
            ("tax", self.tax),
            ("total", self.total),
            ("document_type", self.document_type),
        ]
        for name, field_obj in scalar_fields:
            audit_field(name, field_obj)

        for idx, item in enumerate(self.line_items or []):
            audit_field(f"line_items[{idx}].description", item.description)
            audit_field(f"line_items[{idx}].quantity", item.quantity)
            audit_field(f"line_items[{idx}].unit_price", item.unit_price)
            audit_field(f"line_items[{idx}].amount", item.amount)

        self.review_flags = flags
        return self
