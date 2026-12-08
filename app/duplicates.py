"""Duplicate invoice detection and reviewed invoice history backed by SQLite."""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
import hashlib
from pathlib import Path
import re
import sqlite3
from typing import Literal, Optional, Union

from pydantic import BaseModel, Field

from app.models import Invoice

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "invoices.db"
VENDOR_SIMILARITY_THRESHOLD = 0.85

LEGAL_SUFFIXES = {
    "ltd",
    "limited",
    "plc",
    "inc",
    "llc",
    "llp",
    "corp",
    "corporation",
}

DuplicateMatchType = Literal[
    "EXACT_FILE",
    "SAME_VENDOR_INVOICE",
    "LIKELY_DUPLICATE",
    "POSSIBLE_DUPLICATE",
]

MATCH_PRIORITY: dict[DuplicateMatchType, int] = {
    "EXACT_FILE": 1,
    "SAME_VENDOR_INVOICE": 2,
    "LIKELY_DUPLICATE": 3,
    "POSSIBLE_DUPLICATE": 4,
}


class InvoiceRecord(BaseModel):
    """A previously reviewed invoice stored in SQLite history."""

    id: int
    vendor_normalized: str
    invoice_number_normalized: Optional[str] = None
    invoice_date: Optional[str] = None
    total: Optional[Decimal] = None
    currency: Optional[str] = None
    file_hash: Optional[str] = None
    filename: Optional[str] = None
    created_at: str
    status: str


class DuplicateMatch(BaseModel):
    """A potential or confirmed duplicate match against historical records."""

    match_type: DuplicateMatchType
    similarity: Optional[float] = Field(
        default=None,
        description="Vendor similarity ratio (0.0-1.0) when relevant.",
    )
    message: str
    matched_record: InvoiceRecord


def compute_file_hash(file_bytes: bytes) -> str:
    """Return the lowercase SHA-256 hex digest of raw invoice bytes."""
    return hashlib.sha256(file_bytes).hexdigest()


def normalize_vendor(vendor_name: Optional[str]) -> str:
    """Normalize a supplier name for deterministic matching.

    Lowercases text, removes punctuation, collapses whitespace, and strips
    trailing legal suffixes (ltd, limited, plc, inc, llc, llp, corp, corporation).
    """
    if not vendor_name:
        return ""

    text = vendor_name.lower().strip()
    if not text:
        return ""

    # Remove apostrophes and periods inside acronyms/suffixes (e.g. P.L.C. -> plc),
    # then turn remaining punctuation into spaces so glued separators split cleanly.
    text = re.sub(r"['’.]", "", text)
    text = re.sub(r"[^\w\s]", " ", text)
    tokens = text.split()

    while len(tokens) > 1 and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()

    return " ".join(tokens)


def normalize_invoice_number(invoice_number: Optional[str]) -> Optional[str]:
    """Normalize an invoice number while preserving meaningful alphabetic parts.

    - Uppercases and trims whitespace.
    - Strips an optional leading INV / INVOICE prefix when followed by a separator or digit.
    - Normalizes leading zeros within each numeric segment.
    - Removes separators while retaining a hyphen between separate digit runs to
      prevent false collisions (e.g. 2026-0042 -> 2026-42 vs 20260-042 -> 20260-42).
    """
    if not invoice_number:
        return None

    text = invoice_number.strip().upper()
    if not text:
        return None

    # Strip optional leading INV / INVOICE prefix only when separated or followed by digits,
    # so words like "INVENTORY-0042" retain their prefix.
    prefix_match = re.match(r"^(?:INVOICE|INV)(?:[\s\-_/.:#]+|(?=\d))(.+)$", text)
    if prefix_match:
        remainder = prefix_match.group(1).strip()
        if remainder:
            text = remainder

    # Normalize leading zeros in each contiguous digit run before removing separators.
    text = re.sub(r"\d+", lambda m: m.group(0).lstrip("0") or "0", text)

    # Split into alphanumeric chunks so separators between letters and digits disappear
    # (e.g. AB-42 -> AB42), while preserving a hyphen between adjacent digit chunks.
    parts = [part for part in re.split(r"[\s\-_/.:#]+", text) if part]
    if not parts:
        return None

    # Further strip any stray non-alphanumeric punctuation inside chunks.
    cleaned_parts = [re.sub(r"[^A-Z0-9]", "", part) for part in parts]
    cleaned_parts = [part for part in cleaned_parts if part]
    if not cleaned_parts:
        return None

    result: list[str] = [cleaned_parts[0]]
    for part in cleaned_parts[1:]:
        if result[-1][-1].isdigit() and part[0].isdigit():
            result.append("-")
        result.append(part)

    normalized = "".join(result)
    return normalized or None


def _normalize_currency(currency: Optional[str]) -> Optional[str]:
    if not currency:
        return None
    cleaned = currency.strip().upper()
    return cleaned or None


def _parse_decimal(raw: Optional[str]) -> Optional[Decimal]:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _connect(db_path: Optional[Union[str, Path]] = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Optional[Union[str, Path]] = None) -> None:
    """Safely create the invoices table if it does not already exist."""
    conn = _connect(db_path)
    try:
        with conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS invoices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    vendor_normalized TEXT NOT NULL,
                    invoice_number_normalized TEXT,
                    invoice_date TEXT,
                    total TEXT,
                    currency TEXT,
                    file_hash TEXT,
                    filename TEXT,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL
                )
                """
            )
    finally:
        conn.close()


def _row_to_record(row: sqlite3.Row) -> InvoiceRecord:
    return InvoiceRecord(
        id=row["id"],
        vendor_normalized=row["vendor_normalized"],
        invoice_number_normalized=row["invoice_number_normalized"],
        invoice_date=row["invoice_date"],
        total=_parse_decimal(row["total"]),
        currency=row["currency"],
        file_hash=row["file_hash"],
        filename=row["filename"],
        created_at=row["created_at"],
        status=row["status"],
    )


def record_invoice(
    invoice: Invoice,
    file_hash: Optional[str] = None,
    filename: Optional[str] = None,
    status: str = "REVIEWED",
    db_path: Optional[Union[str, Path]] = None,
) -> InvoiceRecord:
    """Persist an explicitly reviewed invoice to SQLite history."""
    init_db(db_path)
    vendor_norm = normalize_vendor(invoice.vendor_name.value)
    inv_num_norm = normalize_invoice_number(invoice.invoice_number.value)
    inv_date = invoice.invoice_date.value.strip() if invoice.invoice_date.value else None
    total_str = str(invoice.total.value) if invoice.total.value is not None else None
    currency_norm = _normalize_currency(invoice.currency.value)
    created_at = datetime.now(timezone.utc).isoformat()

    conn = _connect(db_path)
    try:
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO invoices (
                    vendor_normalized,
                    invoice_number_normalized,
                    invoice_date,
                    total,
                    currency,
                    file_hash,
                    filename,
                    created_at,
                    status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    vendor_norm,
                    inv_num_norm,
                    inv_date,
                    total_str,
                    currency_norm,
                    file_hash,
                    filename,
                    created_at,
                    status,
                ),
            )
            record_id = cursor.lastrowid
        row = conn.execute(
            "SELECT * FROM invoices WHERE id = ?",
            (record_id,),
        ).fetchone()
        return _row_to_record(row)
    finally:
        conn.close()


def list_records(db_path: Optional[Union[str, Path]] = None) -> list[InvoiceRecord]:
    """Return all recorded invoices ordered from newest to oldest."""
    init_db(db_path)
    conn = _connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM invoices ORDER BY id DESC").fetchall()
        return [_row_to_record(row) for row in rows]
    finally:
        conn.close()


def reset_db(db_path: Optional[Union[str, Path]] = None) -> int:
    """Delete all rows from the invoices table (intended for dev/demo reset only)."""
    init_db(db_path)
    conn = _connect(db_path)
    try:
        with conn:
            cursor = conn.execute("DELETE FROM invoices")
            return cursor.rowcount
    finally:
        conn.close()


def find_duplicates(
    invoice: Invoice,
    file_hash: Optional[str] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> list[DuplicateMatch]:
    """Check an incoming invoice against SQLite history in strict priority order.

    Priority order:
      1. EXACT_FILE: Same SHA-256 file hash.
      2. SAME_VENDOR_INVOICE: Same normalized vendor and normalized invoice number.
      3. LIKELY_DUPLICATE: Same normalized vendor, invoice date, total, and currency.
      4. POSSIBLE_DUPLICATE: Vendor similarity > 0.85 and same normalized invoice number.
    """
    init_db(db_path)
    incoming_vendor = normalize_vendor(invoice.vendor_name.value)
    incoming_inv_num = normalize_invoice_number(invoice.invoice_number.value)
    incoming_date = invoice.invoice_date.value.strip() if invoice.invoice_date.value else None
    incoming_total = invoice.total.value
    incoming_currency = _normalize_currency(invoice.currency.value)

    conn = _connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM invoices ORDER BY id ASC").fetchall()
    finally:
        conn.close()

    matches: list[DuplicateMatch] = []

    for row in rows:
        record = _row_to_record(row)

        # 1. EXACT_FILE
        if file_hash and record.file_hash and file_hash == record.file_hash:
            matches.append(
                DuplicateMatch(
                    match_type="EXACT_FILE",
                    similarity=1.0,
                    message=(
                        f"Exact file duplicate of recorded invoice #{record.id} "
                        f"({record.filename or 'unknown file'}, recorded {record.created_at})."
                    ),
                    matched_record=record,
                )
            )
            continue

        # 2. SAME_VENDOR_INVOICE
        if (
            incoming_vendor
            and record.vendor_normalized
            and incoming_vendor == record.vendor_normalized
            and incoming_inv_num
            and record.invoice_number_normalized
            and incoming_inv_num == record.invoice_number_normalized
        ):
            matches.append(
                DuplicateMatch(
                    match_type="SAME_VENDOR_INVOICE",
                    similarity=1.0,
                    message=(
                        f"Duplicate supplier and invoice number matching recorded invoice #{record.id} "
                        f"({record.vendor_normalized}, #{record.invoice_number_normalized})."
                    ),
                    matched_record=record,
                )
            )
            continue

        # 3. LIKELY_DUPLICATE (requires matching vendor, date, exact Decimal total, and currency)
        if (
            incoming_vendor
            and record.vendor_normalized
            and incoming_vendor == record.vendor_normalized
            and incoming_date
            and record.invoice_date
            and incoming_date == record.invoice_date
            and incoming_total is not None
            and record.total is not None
            and incoming_total == record.total
            and incoming_currency
            and record.currency
            and incoming_currency == record.currency
        ):
            matches.append(
                DuplicateMatch(
                    match_type="LIKELY_DUPLICATE",
                    similarity=1.0,
                    message=(
                        f"Likely duplicate of recorded invoice #{record.id}: same supplier "
                        f"({record.vendor_normalized}), date ({record.invoice_date}), "
                        f"and amount ({record.currency} {record.total})."
                    ),
                    matched_record=record,
                )
            )
            continue

        # 4. POSSIBLE_DUPLICATE (vendor similarity > 0.85 and same normalized invoice number)
        if (
            incoming_vendor
            and record.vendor_normalized
            and incoming_inv_num
            and record.invoice_number_normalized
            and incoming_inv_num == record.invoice_number_normalized
        ):
            ratio = SequenceMatcher(None, incoming_vendor, record.vendor_normalized).ratio()
            if ratio > VENDOR_SIMILARITY_THRESHOLD:
                matches.append(
                    DuplicateMatch(
                        match_type="POSSIBLE_DUPLICATE",
                        similarity=round(ratio, 4),
                        message=(
                            f"Possible duplicate of recorded invoice #{record.id}: similar supplier "
                            f"name ({ratio:.0%} match to '{record.vendor_normalized}') and same "
                            f"invoice number ({record.invoice_number_normalized})."
                        ),
                        matched_record=record,
                    )
                )

    matches.sort(key=lambda m: (MATCH_PRIORITY[m.match_type], m.matched_record.id))
    return matches
