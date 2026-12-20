"""SQLite storage for the dashboard: documents (also the work queue),
match results, approvals and the ledger of booked quantities.

Storage only, no domain logic. One connection per call, so the Streamlit
script and the background worker can use the same Store from different
threads. Quantities are stored as TEXT and read back as Decimal.
"""

import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Callable, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id                  INTEGER PRIMARY KEY,
    file_name           TEXT NOT NULL,
    path                TEXT NOT NULL,
    sha256              TEXT NOT NULL UNIQUE,
    status              TEXT NOT NULL,
    document_type       TEXT,
    type_confidence     REAL,
    supplier            TEXT,
    supplier_confidence REAL,
    document_number     TEXT,
    order_number        TEXT,
    payload             TEXT,
    error               TEXT,
    confirmed           INTEGER NOT NULL DEFAULT 0,
    added_at            TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS documents_status ON documents (status);

CREATE TABLE IF NOT EXISTS match_results (
    invoice_id  INTEGER PRIMARY KEY REFERENCES documents (id) ON DELETE CASCADE,
    result      TEXT NOT NULL,
    approved    INTEGER NOT NULL,
    matched_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    invoice_id  INTEGER PRIMARY KEY REFERENCES documents (id) ON DELETE CASCADE,
    approved_at TEXT NOT NULL,
    override    INTEGER NOT NULL,
    comment     TEXT,
    approved_by TEXT
);

CREATE TABLE IF NOT EXISTS bookings (
    invoice_id     INTEGER NOT NULL REFERENCES approvals (invoice_id) ON DELETE CASCADE,
    order_number   TEXT NOT NULL,
    order_position TEXT NOT NULL,
    quantity       TEXT NOT NULL,
    PRIMARY KEY (invoice_id, order_number, order_position)
);
"""

LedgerKey = tuple[str, str]          # (order number, order position)


class Status(str, Enum):
    QUEUED = "queued"
    PROCESSING = "processing"
    DONE = "done"
    REVIEW = "review"
    FAILED = "failed"


class AlreadyApprovedError(Exception):
    code = "ALREADY_APPROVED"


@dataclass
class DocumentRecord:
    id: int
    file_name: str
    path: str
    sha256: str
    status: Status
    document_type: str | None
    type_confidence: float | None
    supplier: str | None
    supplier_confidence: float | None
    document_number: str | None
    order_number: str | None
    payload: str | None          # extracted document as JSON (model_dump_json)
    error: str | None            # code, e.g. LLM_UNAVAILABLE
    added_at: str
    updated_at: str
    confirmed: bool = False      # type and supplier confirmed by a person

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "DocumentRecord":
        data = dict(row)
        data["status"] = Status(data["status"])
        data["confirmed"] = bool(data.get("confirmed", 0))
        return cls(**data)


@dataclass
class MatchRecord:
    invoice_id: int
    result: str                  # MatchResult as JSON
    approved: bool
    matched_at: str


@dataclass
class ApprovalRecord:
    invoice_id: int
    approved_at: str
    override: bool
    comment: str | None
    approved_by: str | None = None      # None: approved before names were recorded


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)      # executescript manages its own transaction
        try:
            conn.executescript(SCHEMA)
            columns = {r[1] for r in conn.execute("PRAGMA table_info(documents)")}
            if "confirmed" not in columns:            # databases created before it existed
                conn.execute("ALTER TABLE documents ADD COLUMN confirmed INTEGER NOT NULL DEFAULT 0")
                conn.commit()
            columns = {r[1] for r in conn.execute("PRAGMA table_info(approvals)")}
            if "approved_by" not in columns:
                conn.execute("ALTER TABLE approvals ADD COLUMN approved_by TEXT")
                conn.commit()
        finally:
            conn.close()

    @contextmanager
    def _connect(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """One transaction: commit on success, rollback on exception.

        immediate=True takes the write lock at the start, so a read-then-write
        sequence (claim from the queue, approve against the ledger) cannot
        interleave with another writer.
        """
        conn = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # ---------- documents / queue ----------

    def add_document(self, file_name: str, path: Path | str, sha256: str) -> tuple[DocumentRecord, bool]:
        """Queue a document. Returns (record, created); a known hash is not added twice."""
        with self._connect(immediate=True) as conn:
            row = conn.execute("SELECT * FROM documents WHERE sha256 = ?", (sha256,)).fetchone()
            if row is not None:
                return DocumentRecord.from_row(row), False
            now = _now()
            cur = conn.execute(
                "INSERT INTO documents (file_name, path, sha256, status, added_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (file_name, str(path), sha256, Status.QUEUED.value, now, now))
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (cur.lastrowid,)).fetchone()
            return DocumentRecord.from_row(row), True

    def get_document(self, doc_id: int) -> DocumentRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return DocumentRecord.from_row(row) if row else None

    def find_by_sha(self, sha256: str) -> DocumentRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM documents WHERE sha256 = ?", (sha256,)).fetchone()
        return DocumentRecord.from_row(row) if row else None

    def list_documents(self, status: Status | None = None,
                       document_type: str | None = None) -> list[DocumentRecord]:
        query, params = "SELECT * FROM documents WHERE 1 = 1", []
        if status is not None:
            query += " AND status = ?"
            params.append(Status(status).value)
        if document_type is not None:
            query += " AND document_type = ?"
            params.append(document_type)
        with self._connect() as conn:
            rows = conn.execute(query + " ORDER BY id", params).fetchall()
        return [DocumentRecord.from_row(r) for r in rows]

    def claim_next(self) -> DocumentRecord | None:
        """Take the oldest queued document and mark it as processing."""
        with self._connect(immediate=True) as conn:
            row = conn.execute("SELECT * FROM documents WHERE status = ? ORDER BY id LIMIT 1",
                               (Status.QUEUED.value,)).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE documents SET status = ?, updated_at = ? WHERE id = ?",
                         (Status.PROCESSING.value, _now(), row["id"]))
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (row["id"],)).fetchone()
        return DocumentRecord.from_row(row)

    def reset_processing(self) -> int:
        """After a crash: documents stuck in processing go back to the queue."""
        with self._connect() as conn:
            cur = conn.execute("UPDATE documents SET status = ?, updated_at = ? WHERE status = ?",
                               (Status.QUEUED.value, _now(), Status.PROCESSING.value))
        return cur.rowcount

    def save_processing(self, doc_id: int, status: Status, *,
                        document_type: str | None = None, type_confidence: float | None = None,
                        supplier: str | None = None, supplier_confidence: float | None = None,
                        document_number: str | None = None, order_number: str | None = None,
                        payload: str | None = None, error: str | None = None) -> None:
        """Store the outcome of processing one document (all fields replaced)."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE documents SET status = ?, document_type = ?, type_confidence = ?, "
                "supplier = ?, supplier_confidence = ?, document_number = ?, order_number = ?, "
                "payload = ?, error = ?, updated_at = ? WHERE id = ?",
                (Status(status).value, document_type, type_confidence, supplier,
                 supplier_confidence, document_number, order_number, payload, error,
                 _now(), doc_id))

    def confirm(self, doc_id: int, document_type: str, supplier: str) -> None:
        """A person set type and supplier: queue the document again with them."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE documents SET status = ?, document_type = ?, supplier = ?, "
                "type_confidence = 1.0, supplier_confidence = 1.0, confirmed = 1, "
                "error = NULL, updated_at = ? WHERE id = ?",
                (Status.QUEUED.value, document_type, supplier, _now(), doc_id))

    def requeue(self, doc_id: int) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE documents SET status = ?, error = NULL, updated_at = ? WHERE id = ?",
                         (Status.QUEUED.value, _now(), doc_id))

    # ---------- match results ----------

    def save_match(self, invoice_id: int, result_json: str, approved: bool) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO match_results (invoice_id, result, approved, matched_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT (invoice_id) DO UPDATE SET "
                "result = excluded.result, approved = excluded.approved, matched_at = excluded.matched_at",
                (invoice_id, result_json, int(approved), _now()))

    def get_match(self, invoice_id: int) -> MatchRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM match_results WHERE invoice_id = ?",
                               (invoice_id,)).fetchone()
        if row is None:
            return None
        return MatchRecord(row["invoice_id"], row["result"], bool(row["approved"]), row["matched_at"])

    def list_matches(self) -> list[MatchRecord]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM match_results ORDER BY invoice_id").fetchall()
        return [MatchRecord(r["invoice_id"], r["result"], bool(r["approved"]), r["matched_at"])
                for r in rows]

    # ---------- approvals and ledger ----------

    @staticmethod
    def _ledger(conn: sqlite3.Connection, exclude_invoice: int | None) -> dict[LedgerKey, Decimal]:
        rows = conn.execute(
            "SELECT order_number, order_position, quantity FROM bookings WHERE invoice_id IS NOT ?",
            (exclude_invoice,)).fetchall()
        ledger: dict[LedgerKey, Decimal] = defaultdict(Decimal)
        for r in rows:
            ledger[(r["order_number"], r["order_position"])] += Decimal(r["quantity"])
        return dict(ledger)

    def ledger(self, exclude_invoice: int | None = None) -> dict[LedgerKey, Decimal]:
        """Booked quantity per (order number, position) of all approved invoices.

        exclude_invoice leaves out that invoice's own bookings, so re-opening an
        approved invoice shows the same result as at approval time.
        """
        with self._connect() as conn:
            return self._ledger(conn, exclude_invoice)

    def approve(self, invoice_id: int,
                decide: Callable[[dict[LedgerKey, Decimal]], dict[LedgerKey, Decimal]],
                *, override: bool = False, comment: str | None = None,
                approved_by: str | None = None) -> dict[LedgerKey, Decimal]:
        """Approve an invoice and book its quantities in one transaction.

        `decide` receives the current ledger (without this invoice) and returns
        the quantities to book, or raises to abort. Holding the write lock while
        deciding prevents two invoices from booking the same open quantity.
        """
        with self._connect(immediate=True) as conn:
            if conn.execute("SELECT 1 FROM approvals WHERE invoice_id = ?", (invoice_id,)).fetchone():
                raise AlreadyApprovedError(invoice_id)
            bookings = decide(self._ledger(conn, invoice_id))
            conn.execute("INSERT INTO approvals (invoice_id, approved_at, override, comment, approved_by) "
                         "VALUES (?, ?, ?, ?, ?)",
                         (invoice_id, _now(), int(override), comment, approved_by))
            conn.executemany(
                "INSERT INTO bookings (invoice_id, order_number, order_position, quantity) "
                "VALUES (?, ?, ?, ?)",
                [(invoice_id, number, position, str(quantity))
                 for (number, position), quantity in bookings.items()])
        return bookings

    def revoke(self, invoice_id: int) -> bool:
        """Withdraw an approval; its bookings are removed with it."""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM approvals WHERE invoice_id = ?", (invoice_id,))
        return cur.rowcount > 0

    def get_approval(self, invoice_id: int) -> ApprovalRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM approvals WHERE invoice_id = ?", (invoice_id,)).fetchone()
        if row is None:
            return None
        return ApprovalRecord(row["invoice_id"], row["approved_at"], bool(row["override"]),
                              row["comment"], row["approved_by"])

    def list_approvals(self) -> list[ApprovalRecord]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM approvals ORDER BY invoice_id").fetchall()
        return [ApprovalRecord(r["invoice_id"], r["approved_at"], bool(r["override"]), r["comment"],
                               r["approved_by"])
                for r in rows]

    def bookings(self, invoice_id: int) -> dict[LedgerKey, Decimal]:
        with self._connect() as conn:
            rows = conn.execute("SELECT order_number, order_position, quantity FROM bookings "
                                "WHERE invoice_id = ?", (invoice_id,)).fetchall()
        return {(r["order_number"], r["order_position"]): Decimal(r["quantity"]) for r in rows}
