"""Duplicate invoice detection and reviewed invoice history backed by SQLite."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Literal, Optional, Union
import uuid

from pydantic import BaseModel, Field

from app.models import Invoice

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "invoices.db"
VENDOR_SIMILARITY_THRESHOLD = 0.85
PENDING_ANALYSIS_TTL_SECONDS = 3600  # 1 hour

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


class PendingAnalysis(BaseModel):
    """Server-side record binding an analysis_id to a document hash and extracted Invoice."""

    analysis_id: str
    file_hash: str
    invoice_json: str
    created_at: str
    expires_at: str
    consumed_at: Optional[str] = None


class PendingAnalysisError(Exception):
    """Raised when a pending analysis reference is invalid, mismatched, expired, or reused."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class DuplicateRecordError(Exception):
    """Raised when attempting to insert a confirmed duplicate invoice record."""

    def __init__(self, match_type: DuplicateMatchType, message: str) -> None:
        super().__init__(message)
        self.match_type = match_type
        self.message = message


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


def resolve_db_path(db_path: Optional[Union[str, Path]] = None) -> Path:
    """Resolve the SQLite file path from an explicit override, DATABASE_PATH, or local default."""
    if db_path is not None:
        return Path(db_path)
    env_db_path = os.environ.get("DATABASE_PATH", "").strip()
    if env_db_path:
        return Path(env_db_path)
    return DEFAULT_DB_PATH


def _connect(db_path: Optional[Union[str, Path]] = None) -> sqlite3.Connection:
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Optional[Union[str, Path]] = None) -> None:
    """Safely create the invoices and pending_analyses tables and uniqueness indexes."""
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
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_file_hash
                ON invoices(file_hash)
                WHERE file_hash IS NOT NULL AND file_hash != ''
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_vendor_invoice
                ON invoices(vendor_normalized, invoice_number_normalized)
                WHERE vendor_normalized != ''
                  AND invoice_number_normalized IS NOT NULL
                  AND invoice_number_normalized != ''
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_analyses (
                    analysis_id TEXT PRIMARY KEY,
                    file_hash TEXT NOT NULL,
                    invoice_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT
                )
                """
            )
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(pending_analyses)").fetchall()
            }
            if "expires_at" not in existing_cols:
                conn.execute(
                    "ALTER TABLE pending_analyses ADD COLUMN expires_at TEXT NOT NULL DEFAULT ''"
                )
            if "consumed_at" not in existing_cols:
                conn.execute(
                    "ALTER TABLE pending_analyses ADD COLUMN consumed_at TEXT"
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


def save_pending_analysis(
    invoice: Invoice,
    file_hash: str,
    db_path: Optional[Union[str, Path]] = None,
    ttl_seconds: int = PENDING_ANALYSIS_TTL_SECONDS,
) -> str:
    """Store an expiring extracted analysis bound to file_hash without recording into history."""
    init_db(db_path)
    analysis_id = uuid.uuid4().hex
    canonical_json = json.dumps(invoice.model_dump(mode="json"), sort_keys=True)
    now = datetime.now(timezone.utc)
    created_at = now.isoformat()
    expires_at = (now + timedelta(seconds=ttl_seconds)).isoformat()

    conn = _connect(db_path)
    try:
        with conn:
            # Opportunistically prune expired pending analyses to prevent unbounded growth.
            conn.execute(
                "DELETE FROM pending_analyses WHERE expires_at != '' AND expires_at < ?",
                (created_at,),
            )
            conn.execute(
                """
                INSERT INTO pending_analyses (
                    analysis_id, file_hash, invoice_json, created_at, expires_at, consumed_at
                )
                VALUES (?, ?, ?, ?, ?, NULL)
                """,
                (analysis_id, file_hash, canonical_json, created_at, expires_at),
            )
        return analysis_id
    finally:
        conn.close()


def get_pending_analysis(
    analysis_id: str,
    db_path: Optional[Union[str, Path]] = None,
) -> Optional[PendingAnalysis]:
    """Retrieve a server-side pending analysis by analysis_id."""
    init_db(db_path)
    conn = _connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT analysis_id, file_hash, invoice_json, created_at, expires_at, consumed_at
            FROM pending_analyses WHERE analysis_id = ?
            """,
            (analysis_id,),
        ).fetchone()
        if row is None:
            return None
        return PendingAnalysis(
            analysis_id=row["analysis_id"],
            file_hash=row["file_hash"],
            invoice_json=row["invoice_json"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            consumed_at=row["consumed_at"],
        )
    finally:
        conn.close()


def _check_confirmed_duplicate_in_tx(
    conn: sqlite3.Connection,
    file_hash: Optional[str],
    vendor_norm: str,
    inv_num_norm: Optional[str],
) -> None:
    if file_hash:
        existing_hash = conn.execute(
            "SELECT * FROM invoices WHERE file_hash = ? LIMIT 1",
            (file_hash,),
        ).fetchone()
        if existing_hash is not None:
            rec = _row_to_record(existing_hash)
            raise DuplicateRecordError(
                "EXACT_FILE",
                (
                    f"Exact file duplicate of recorded invoice #{rec.id} "
                    f"({rec.filename or 'unknown file'}, recorded {rec.created_at})."
                ),
            )

    if vendor_norm and inv_num_norm:
        existing_vendor_inv = conn.execute(
            """
            SELECT * FROM invoices
            WHERE vendor_normalized = ? AND invoice_number_normalized = ?
            LIMIT 1
            """,
            (vendor_norm, inv_num_norm),
        ).fetchone()
        if existing_vendor_inv is not None:
            rec = _row_to_record(existing_vendor_inv)
            raise DuplicateRecordError(
                "SAME_VENDOR_INVOICE",
                (
                    f"Duplicate supplier and invoice number matching recorded invoice #{rec.id} "
                    f"({rec.vendor_normalized}, #{rec.invoice_number_normalized})."
                ),
            )


def _insert_invoice_in_tx(
    conn: sqlite3.Connection,
    invoice: Invoice,
    file_hash: Optional[str],
    filename: Optional[str],
    status: str,
    created_at: str,
) -> InvoiceRecord:
    vendor_norm = normalize_vendor(invoice.vendor_name.value)
    inv_num_norm = normalize_invoice_number(invoice.invoice_number.value)
    inv_date = invoice.invoice_date.value.strip() if invoice.invoice_date.value else None
    total_str = str(invoice.total.value) if invoice.total.value is not None else None
    currency_norm = _normalize_currency(invoice.currency.value)

    _check_confirmed_duplicate_in_tx(conn, file_hash, vendor_norm, inv_num_norm)

    try:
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
    except sqlite3.IntegrityError as exc:
        raise DuplicateRecordError(
            "EXACT_FILE",
            "Duplicate invoice record blocked by database uniqueness constraint.",
        ) from exc

    record_id = cursor.lastrowid
    row = conn.execute(
        "SELECT * FROM invoices WHERE id = ?",
        (record_id,),
    ).fetchone()
    return _row_to_record(row)


def consume_pending_and_record(
    analysis_id: str,
    file_hash: str,
    client_invoice: Invoice,
    filename: Optional[str] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> InvoiceRecord:
    """Atomically verify, consume a single-use analysis_id, revalidate, and record invoice."""
    from app.validator import validate_invoice

    init_db(db_path)
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()

    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT analysis_id, file_hash, invoice_json, created_at, expires_at, consumed_at
            FROM pending_analyses WHERE analysis_id = ?
            """,
            (analysis_id,),
        ).fetchone()
        if row is None:
            raise PendingAnalysisError(
                "Unknown analysis_id. Please analyze the document before recording.",
                status_code=400,
            )

        if row["consumed_at"] is not None:
            raise PendingAnalysisError(
                "This analysis_id has already been used to record an invoice.",
                status_code=409,
            )

        expires_at_raw = row["expires_at"]
        if not expires_at_raw:
            raise PendingAnalysisError(
                "This analysis_id has expired. Please re-analyze the document.",
                status_code=400,
            )
        try:
            expires_at = datetime.fromisoformat(expires_at_raw)
        except ValueError as exc:
            raise PendingAnalysisError(
                "Stored analysis expiration timestamp is invalid.",
                status_code=400,
            ) from exc

        if now > expires_at:
            raise PendingAnalysisError(
                "This analysis_id has expired. Please re-analyze the document.",
                status_code=400,
            )

        if row["file_hash"] != file_hash:
            raise PendingAnalysisError(
                "Uploaded file does not match the document bound to this analysis_id.",
                status_code=400,
            )

        server_invoice = Invoice.model_validate(
            json.loads(row["invoice_json"], parse_float=Decimal)
        )
        if client_invoice.model_dump(mode="json") != server_invoice.model_dump(mode="json"):
            raise PendingAnalysisError(
                "Submitted invoice data does not match the server-extracted analysis.",
                status_code=400,
            )

        validation = validate_invoice(server_invoice)
        if validation.verdict == "DO_NOT_PAY_YET":
            raise PendingAnalysisError(
                "Cannot record invoice that failed validation (DO_NOT_PAY_YET): "
                + "; ".join(validation.reasons),
                status_code=400,
            )

        record_status = (
            "REVIEWED"
            if validation.verdict == "SAFE_TO_REVIEW_QUICKLY"
            else "REVIEWED_WITH_WARNINGS"
        )

        # Insert into invoices first so a duplicate error does not consume the pending row
        # unexpectedly, or consume inside the same atomic transaction: both roll back on error!
        record = _insert_invoice_in_tx(
            conn=conn,
            invoice=server_invoice,
            file_hash=file_hash,
            filename=filename,
            status=record_status,
            created_at=now_iso,
        )

        update_cur = conn.execute(
            """
            UPDATE pending_analyses
            SET consumed_at = ?
            WHERE analysis_id = ? AND consumed_at IS NULL
            """,
            (now_iso, analysis_id),
        )
        if update_cur.rowcount != 1:
            raise PendingAnalysisError(
                "This analysis_id has already been used to record an invoice.",
                status_code=409,
            )

        conn.commit()
        return record
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def record_invoice(
    invoice: Invoice,
    file_hash: Optional[str] = None,
    filename: Optional[str] = None,
    status: str = "REVIEWED",
    db_path: Optional[Union[str, Path]] = None,
) -> InvoiceRecord:
    """Persist an explicitly reviewed invoice atomically, blocking confirmed duplicates."""
    init_db(db_path)
    created_at = datetime.now(timezone.utc).isoformat()

    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        record = _insert_invoice_in_tx(
            conn=conn,
            invoice=invoice,
            file_hash=file_hash,
            filename=filename,
            status=status,
            created_at=created_at,
        )
        conn.commit()
        return record
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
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
    """Delete all rows from invoices and pending_analyses (intended for dev/demo reset only)."""
    init_db(db_path)
    conn = _connect(db_path)
    try:
        with conn:
            cursor = conn.execute("DELETE FROM invoices")
            conn.execute("DELETE FROM pending_analyses")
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
