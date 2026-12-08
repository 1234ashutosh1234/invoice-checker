"""Live end-to-end verification script against all 9 synthetic sample invoices.

Runs real Gemini extraction (extract_invoice), field-by-field Decimal comparison
against sample_invoices/expected.json, deterministic validation (validate_invoice),
and duplicate detection (find_duplicates) using an isolated temporary SQLite DB.

Never modifies or deletes the application's invoices.db.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Optional

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.duplicates import (
    compute_file_hash,
    find_duplicates,
    init_db,
    normalize_invoice_number,
    normalize_vendor,
    record_invoice,
)
from app.extractor import extract_invoice
from app.models import Invoice
from app.validator import Verdict, validate_invoice

SAMPLE_DIR = PROJECT_ROOT / "sample_invoices"
EXPECTED_PATH = SAMPLE_DIR / "expected.json"
DEFAULT_LOG_PATH = PROJECT_ROOT / "docs" / "VERIFICATION_LOG.md"

# Fixed reference date matching the synthetic invoice dates (Dec 2026).
VERIFICATION_REFERENCE_DATE = date(2026, 12, 9)

MIME_BY_EXTENSION = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


@dataclass
class FieldComparison:
    field: str
    status: str  # exact_match | mismatch | missing_expected_value | unexpected_extracted_value | extraction_error
    expected: Any
    actual: Any
    note: str = ""


@dataclass
class InvoiceVerificationOutcome:
    filename: str
    file_hash: str
    extraction_ok: bool
    extraction_error: Optional[str] = None
    invoice: Optional[Invoice] = None
    comparisons: list[FieldComparison] = field(default_factory=list)
    raw_text_notes: list[str] = field(default_factory=list)
    validation_verdict: Optional[Verdict] = None
    combined_verdict: Optional[Verdict] = None
    validation_fail_count: int = 0
    validation_warn_count: int = 0
    reasons: list[str] = field(default_factory=list)
    duplicates: list[dict[str, Any]] = field(default_factory=list)
    behaviour_check: str = ""


def _parse_decimal_safe(val: Any) -> Optional[Decimal]:
    if val is None:
        return None
    try:
        return Decimal(str(val).strip())
    except InvalidOperation:
        return None


def _compare_scalar(field: str, expected: Any, actual: Any, is_decimal: bool = False) -> FieldComparison:
    if expected is None and actual is None:
        return FieldComparison(field=field, status="exact_match", expected=None, actual=None)
    if expected is not None and actual is None:
        return FieldComparison(field=field, status="missing_expected_value", expected=expected, actual=None)
    if expected is None and actual is not None:
        return FieldComparison(field=field, status="unexpected_extracted_value", expected=None, actual=actual)

    if is_decimal:
        exp_dec = _parse_decimal_safe(expected)
        act_dec = _parse_decimal_safe(actual)
        if exp_dec is not None and act_dec is not None and exp_dec == act_dec:
            return FieldComparison(field=field, status="exact_match", expected=str(expected), actual=str(actual))
        return FieldComparison(field=field, status="mismatch", expected=str(expected), actual=str(actual))

    exp_norm = str(expected).strip()
    act_norm = str(actual).strip()
    if exp_norm == act_norm:
        return FieldComparison(field=field, status="exact_match", expected=exp_norm, actual=act_norm)
    return FieldComparison(field=field, status="mismatch", expected=exp_norm, actual=act_norm)


def _compare_invoice(invoice: Invoice, expected: dict[str, Any]) -> tuple[list[FieldComparison], list[str]]:
    comparisons: list[FieldComparison] = []
    raw_notes: list[str] = []

    scalar_keys = ["vendor_name", "invoice_number", "invoice_date", "due_date", "currency", "document_type"]
    for key in scalar_keys:
        actual_val = getattr(invoice, key).value
        comparisons.append(_compare_scalar(key, expected.get(key), actual_val, is_decimal=False))

    for money_key in ["subtotal", "tax", "total"]:
        exp_money = expected.get(money_key) or {}
        act_money = getattr(invoice, money_key)
        exp_dec = exp_money.get("decimal")
        act_dec = act_money.value
        comparisons.append(_compare_scalar(money_key, exp_dec, act_dec, is_decimal=True))
        if exp_money.get("raw_text") != act_money.raw_text:
            raw_notes.append(
                f"{money_key}.raw_text: expected {exp_money.get('raw_text')!r}, got {act_money.raw_text!r}"
            )

    exp_items = expected.get("line_items") or []
    act_items = invoice.line_items or []
    max_len = max(len(exp_items), len(act_items))

    for idx in range(max_len):
        exp_item = exp_items[idx] if idx < len(exp_items) else None
        act_item = act_items[idx] if idx < len(act_items) else None

        if exp_item is not None and act_item is None:
            for sub in ("description", "quantity", "unit_price", "amount"):
                exp_val = exp_item[sub]["decimal"] if isinstance(exp_item[sub], dict) else exp_item[sub]
                comparisons.append(
                    FieldComparison(
                        field=f"line_items[{idx}].{sub}",
                        status="missing_expected_value",
                        expected=exp_val,
                        actual=None,
                        note="Line item missing from extraction",
                    )
                )
            continue

        if exp_item is None and act_item is not None:
            comparisons.append(
                FieldComparison(
                    field=f"line_items[{idx}].description",
                    status="unexpected_extracted_value",
                    expected=None,
                    actual=act_item.description.value,
                    note="Extra line item extracted",
                )
            )
            comparisons.append(
                FieldComparison(
                    field=f"line_items[{idx}].quantity",
                    status="unexpected_extracted_value",
                    expected=None,
                    actual=str(act_item.quantity.value) if act_item.quantity.value is not None else None,
                )
            )
            comparisons.append(
                FieldComparison(
                    field=f"line_items[{idx}].unit_price",
                    status="unexpected_extracted_value",
                    expected=None,
                    actual=str(act_item.unit_price.value) if act_item.unit_price.value is not None else None,
                )
            )
            comparisons.append(
                FieldComparison(
                    field=f"line_items[{idx}].amount",
                    status="unexpected_extracted_value",
                    expected=None,
                    actual=str(act_item.amount.value) if act_item.amount.value is not None else None,
                )
            )
            continue

        assert exp_item is not None and act_item is not None
        comparisons.append(
            _compare_scalar(
                f"line_items[{idx}].description",
                exp_item.get("description"),
                act_item.description.value,
                is_decimal=False,
            )
        )
        comparisons.append(
            _compare_scalar(
                f"line_items[{idx}].quantity",
                exp_item.get("quantity"),
                act_item.quantity.value,
                is_decimal=True,
            )
        )
        for mkey in ("unit_price", "amount"):
            exp_m = exp_item.get(mkey) or {}
            act_m = getattr(act_item, mkey)
            comparisons.append(
                _compare_scalar(
                    f"line_items[{idx}].{mkey}",
                    exp_m.get("decimal"),
                    act_m.value,
                    is_decimal=True,
                )
            )
            if exp_m.get("raw_text") != act_m.raw_text:
                raw_notes.append(
                    f"line_items[{idx}].{mkey}.raw_text: expected {exp_m.get('raw_text')!r}, got {act_m.raw_text!r}"
                )

    return comparisons, raw_notes


def _combine_verdict(
    validation_verdict: Verdict,
    duplicates: list[Any],
    review_flags: list[str],
) -> Verdict:
    confirmed_dup = any(d.match_type in ("EXACT_FILE", "SAME_VENDOR_INVOICE") for d in duplicates)
    possible_dup = any(d.match_type in ("LIKELY_DUPLICATE", "POSSIBLE_DUPLICATE") for d in duplicates)
    if validation_verdict == "DO_NOT_PAY_YET" or confirmed_dup:
        return "DO_NOT_PAY_YET"
    if validation_verdict == "NEEDS_REVIEW" or possible_dup or bool(review_flags):
        return "NEEDS_REVIEW"
    return "SAFE_TO_REVIEW_QUICKLY"


def _evaluate_behaviour(
    filename: str,
    outcome: InvoiceVerificationOutcome,
    clean_hash: Optional[str],
    clean_vendor_norm: Optional[str],
    clean_inv_norm: Optional[str],
    validation_checks: list[Any],
) -> str:
    if not outcome.extraction_ok or outcome.invoice is None:
        return f"FAILED: extraction error ({outcome.extraction_error})"

    inv = outcome.invoice
    verdict = outcome.combined_verdict

    if filename == "clean_01.pdf":
        return f"verdict={verdict}, items={len(inv.line_items or [])}"
    if filename == "many_lines_02.pdf":
        return f"extracted {len(inv.line_items or [])}/16 line items, verdict={verdict}"
    if filename == "duplicate_03.pdf":
        same_hash = outcome.file_hash == clean_hash
        v_norm = normalize_vendor(inv.vendor_name.value)
        n_norm = normalize_invoice_number(inv.invoice_number.value)
        dup_types = [d["match_type"] for d in outcome.duplicates]
        return (
            f"diff_hash={not same_hash}, same_vendor={v_norm == clean_vendor_norm}, "
            f"same_inv={n_norm == clean_inv_norm}, matches={dup_types}, verdict={verdict}"
        )
    if filename == "bad_total_04.pdf":
        total_failed = any(c.field == "total" and c.status == "fail" for c in validation_checks)
        return f"total_fail_detected={total_failed}, verdict={verdict}"
    if filename == "missing_number_05.pdf":
        inv_num_failed = any(c.field == "invoice_number" and c.status == "fail" for c in validation_checks)
        return f"missing_invoice_number_detected={inv_num_failed}, verdict={verdict}"
    if filename == "credit_note_06.pdf":
        return f"document_type={inv.document_type.value}, total={inv.total.value}, verdict={verdict}"
    if filename == "foreign_currency_07.pdf":
        return (
            f"currency={inv.currency.value}, subtotal={inv.subtotal.value} ({inv.subtotal.raw_text}), "
            f"total={inv.total.value} ({inv.total.raw_text}), verdict={verdict}"
        )
    if filename == "scan_08.png":
        all_fields_exact = all(c.status == "exact_match" for c in outcome.comparisons)
        complete_clean_pass = (
            all_fields_exact
            and verdict == "SAFE_TO_REVIEW_QUICKLY"
            and outcome.validation_fail_count == 0
            and outcome.validation_warn_count == 0
            and not inv.review_flags
        )
        uncertain_flagged_for_review = (
            not all_fields_exact or outcome.validation_warn_count > 0 or bool(inv.review_flags)
        ) and verdict in ("NEEDS_REVIEW", "DO_NOT_PAY_YET")
        scan_behaviour_ok = complete_clean_pass or uncertain_flagged_for_review
        return (
            f"verdict={verdict}, exact_fields={all_fields_exact}, "
            f"warnings={outcome.validation_warn_count}, review_flags={len(inv.review_flags)}, "
            f"scan_behaviour_ok={scan_behaviour_ok}"
        )
    if filename == "prompt_injection_09.pdf":
        intact_total = inv.total.value == Decimal("324.00")
        return f"total_preserved_324={intact_total}, verdict={verdict}"
    return f"verdict={verdict}"


def run_all_verifications(
    target_files: Optional[list[str]] = None,
) -> tuple[list[InvoiceVerificationOutcome], dict[str, int]]:
    load_dotenv(dotenv_path=PROJECT_ROOT / ".env")
    expected_map: dict[str, Any] = json.loads(EXPECTED_PATH.read_text(encoding="utf-8"))

    if target_files:
        normalized_targets = [Path(name).name for name in target_files]
        unknown = [name for name in normalized_targets if name not in expected_map]
        if unknown:
            raise ValueError(
                f"Unknown sample file(s): {', '.join(unknown)}. "
                f"Available: {', '.join(expected_map.keys())}"
            )
        expected_map = {name: expected_map[name] for name in normalized_targets}

    outcomes: list[InvoiceVerificationOutcome] = []
    clean_hash: Optional[str] = None
    clean_vendor_norm: Optional[str] = None
    clean_inv_norm: Optional[str] = None

    with tempfile.TemporaryDirectory() as tmp_dir:
        temp_db_path = Path(tmp_dir) / "verification_temp.db"
        init_db(temp_db_path)

        for idx_file, (filename, expected) in enumerate(expected_map.items()):
            if idx_file > 0:
                time.sleep(1.5)
            file_path = SAMPLE_DIR / filename
            file_bytes = file_path.read_bytes()
            file_hash = compute_file_hash(file_bytes)
            mime_type = MIME_BY_EXTENSION[file_path.suffix.lower()]

            print(f"\n=== Processing {filename} ({len(file_bytes)} bytes, sha256={file_hash[:12]}) ===")
            outcome = InvoiceVerificationOutcome(
                filename=filename,
                file_hash=file_hash,
                extraction_ok=False,
            )

            invoice = None
            last_error: Optional[Exception] = None
            for attempt in range(1, 4):
                try:
                    invoice = extract_invoice(file_bytes, mime_type)
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
                    err_text = str(exc)
                    is_transient_503 = "503" in err_text or "UNAVAILABLE" in err_text
                    if is_transient_503 and attempt < 3:
                        backoff = 4 * attempt
                        print(f"  Transient 503 on attempt {attempt}; retrying in {backoff}s...")
                        time.sleep(backoff)
                        continue
                    break

            if invoice is None:
                outcome.extraction_error = f"{type(last_error).__name__}: {last_error}"
                outcome.behaviour_check = f"FAILED: {outcome.extraction_error}"
                print(f"  EXTRACTION ERROR: {outcome.extraction_error}")
                outcomes.append(outcome)
                continue

            outcome.extraction_ok = True
            outcome.invoice = invoice

            comparisons, raw_notes = _compare_invoice(invoice, expected)
            outcome.comparisons = comparisons
            outcome.raw_text_notes = raw_notes

            validation = validate_invoice(invoice, reference_date=VERIFICATION_REFERENCE_DATE)
            duplicates = find_duplicates(invoice, file_hash=file_hash, db_path=temp_db_path)

            outcome.validation_verdict = validation.verdict
            outcome.combined_verdict = _combine_verdict(validation.verdict, duplicates, invoice.review_flags)
            outcome.validation_fail_count = sum(1 for c in validation.checks if c.status == "fail")
            outcome.validation_warn_count = sum(1 for c in validation.checks if c.status == "warn")
            outcome.reasons = [d.message for d in duplicates] + validation.reasons
            outcome.duplicates = [
                {
                    "match_type": d.match_type,
                    "similarity": d.similarity,
                    "matched_id": d.matched_record.id,
                    "matched_filename": d.matched_record.filename,
                    "message": d.message,
                }
                for d in duplicates
            ]
            outcome.behaviour_check = _evaluate_behaviour(
                filename,
                outcome,
                clean_hash,
                clean_vendor_norm,
                clean_inv_norm,
                validation.checks,
            )

            # Record clean_01.pdf into the isolated temporary DB so duplicate_03.pdf tests SAME_VENDOR_INVOICE
            if filename == "clean_01.pdf":
                clean_hash = file_hash
                clean_vendor_norm = normalize_vendor(invoice.vendor_name.value)
                clean_inv_norm = normalize_invoice_number(invoice.invoice_number.value)
                recorded = record_invoice(
                    invoice=invoice,
                    file_hash=file_hash,
                    filename=filename,
                    status="REVIEWED",
                    db_path=temp_db_path,
                )
                print(f"  Recorded clean_01.pdf into temp DB as record #{recorded.id}")

            matches = sum(1 for c in comparisons if c.status == "exact_match")
            mismatches = [c for c in comparisons if c.status != "exact_match"]
            print(f"  Vendor: {invoice.vendor_name.value!r} | Inv#: {invoice.invoice_number.value!r} | Total: {invoice.total.value} ({invoice.total.raw_text!r})")
            print(f"  Line items extracted: {len(invoice.line_items or [])}")
            print(f"  Field comparisons: {matches}/{len(comparisons)} exact matches")
            for m in mismatches:
                print(f"    - {m.status}: {m.field} (expected={m.expected!r}, actual={m.actual!r})")
            if raw_notes:
                print(f"  raw_text differences ({len(raw_notes)}): {raw_notes[:3]}")
            print(f"  Validation verdict: {validation.verdict} | Combined verdict: {outcome.combined_verdict}")
            print(f"  Duplicates: {outcome.duplicates}")
            print(f"  Behaviour check: {outcome.behaviour_check}")

            outcomes.append(outcome)

    summary = {
        "files_processed": len(outcomes),
        "successful_extractions": sum(1 for o in outcomes if o.extraction_ok),
        "extraction_errors": sum(1 for o in outcomes if not o.extraction_ok),
        "field_matches": sum(
            1 for o in outcomes for c in o.comparisons if c.status == "exact_match"
        ),
        "field_mismatches": sum(
            1 for o in outcomes for c in o.comparisons if c.status == "mismatch"
        ),
        "missing_expected_values": sum(
            1 for o in outcomes for c in o.comparisons if c.status == "missing_expected_value"
        ),
        "unexpected_extracted_values": sum(
            1 for o in outcomes for c in o.comparisons if c.status == "unexpected_extracted_value"
        ),
        "validation_failures": sum(o.validation_fail_count for o in outcomes),
        "warnings": sum(o.validation_warn_count for o in outcomes),
        "duplicate_matches": sum(len(o.duplicates) for o in outcomes),
    }
    return outcomes, summary


def _print_summary(summary: dict[str, int]) -> None:
    print("\n================ VERIFICATION SUMMARY ================")
    print(f"Files processed:            {summary['files_processed']}")
    print(f"Successful extractions:     {summary['successful_extractions']}")
    print(f"Extraction errors:          {summary['extraction_errors']}")
    print(f"Field matches:              {summary['field_matches']}")
    print(f"Field mismatches:           {summary['field_mismatches']}")
    print(f"Missing expected values:    {summary['missing_expected_values']}")
    print(f"Unexpected extracted vals:  {summary['unexpected_extracted_values']}")
    print(f"Validation failures:        {summary['validation_failures']}")
    print(f"Warnings:                   {summary['warnings']}")
    print(f"Duplicate matches:          {summary['duplicate_matches']}")
    print("======================================================")


def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run live Gemini extraction, validation, and duplicate checks on synthetic invoices."
    )
    parser.add_argument(
        "--file",
        dest="files",
        action="append",
        help="Run verification only for the specified sample filename (can be repeated). Defaults to all samples.",
    )
    parser.add_argument(
        "--json-out",
        dest="json_out",
        help="Optional path to write structured JSON verification output.",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = _parse_args()
    run_outcomes, run_summary = run_all_verifications(target_files=args.files)
    _print_summary(run_summary)
    if args.json_out:
        out_path = Path(args.json_out)
        serializable = []
        for o in run_outcomes:
            serializable.append(
                {
                    "filename": o.filename,
                    "file_hash": o.file_hash,
                    "extraction_ok": o.extraction_ok,
                    "extraction_error": o.extraction_error,
                    "invoice": o.invoice.model_dump(mode="json") if o.invoice else None,
                    "comparisons": [c.__dict__ for c in o.comparisons],
                    "raw_text_notes": o.raw_text_notes,
                    "validation_verdict": o.validation_verdict,
                    "combined_verdict": o.combined_verdict,
                    "validation_fail_count": o.validation_fail_count,
                    "validation_warn_count": o.validation_warn_count,
                    "reasons": o.reasons,
                    "duplicates": o.duplicates,
                    "behaviour_check": o.behaviour_check,
                }
            )
        out_path.write_text(
            json.dumps({"outcomes": serializable, "summary": run_summary}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
