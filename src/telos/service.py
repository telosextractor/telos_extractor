"""Service layer: everything the dashboard calls. The UI renders, this decides.

Queue and processing, review (confirm type and supplier, retrain), matching
of invoices against the stored orders, ABs and the ledger, approval with
bookings, order overview and statistics. See docs/dashboard-plan.md.
"""

import csv
import hashlib
import json
import logging
import shutil
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Callable

from telos.extraction.classifier import DocumentClassifier, Prediction
from telos.extraction.llm_extractor import LLMExtractor
from telos.extraction.text import extract_text, render_pages
from telos.extraction.training import add_label, load_dataset, train
from telos.inbox.watcher import _free_name
from telos.models import (DeliveryNote, Document, DocumentType, Finding, Invoice, Line,
                          MatchResult, OrderConfirmation, PurchaseOrder, Severity)
from telos.pipeline import NeedsReviewError, ProcessedDocument, process_text
from telos.rules.matching import (MatchContext, PositionStatus, match_confirmation,
                                  match_invoice, order_status)
from telos.store import ApprovalRecord, DocumentRecord, LedgerKey, Status, Store

log = logging.getLogger(__name__)


class NotAPdfError(ValueError):
    code = "NOT_A_PDF"


class ClassifierMissingError(RuntimeError):
    code = "CLASSIFIER_MISSING"


class NotAnInvoiceError(ValueError):
    code = "NOT_AN_INVOICE"


class ApprovalBlockedError(Exception):
    """The invoice has errors: approval only with override and comment."""
    code = "APPROVAL_BLOCKED"


class CommentRequiredError(ValueError):
    code = "COMMENT_REQUIRED"


class ApproverRequiredError(ValueError):
    code = "APPROVER_REQUIRED"


class InvalidLabelError(ValueError):
    code = "INVALID_LABEL"


@dataclass
class InvoiceOverview:
    record: DocumentRecord
    invoice: Invoice
    result: MatchResult | None
    approval: ApprovalRecord | None

    @property
    def state(self) -> str:
        """approved · approved_override · ready (no errors) · blocked · unmatched"""
        if self.approval is not None:
            return "approved_override" if self.approval.override else "approved"
        if self.result is None:
            return "unmatched"
        return "ready" if self.result.approved else "blocked"

    @property
    def errors(self) -> int:
        return sum(f.severity is Severity.ERROR for f in self.result.findings) if self.result else 0

    @property
    def notices(self) -> int:
        return sum(f.severity is Severity.NOTICE for f in self.result.findings) if self.result else 0


@dataclass
class OrderOverview:
    record: DocumentRecord
    order: PurchaseOrder
    confirmation: OrderConfirmation | None
    positions: list[PositionStatus]
    confirmation_findings: list[Finding]


@dataclass
class Statistics:
    documents: dict[Status, int]
    invoices: int                     # processed invoices
    approved: int
    approved_with_override: int
    ready: int                        # matched, no errors, not yet approved
    blocked: int                      # matched, with errors, not yet approved
    finding_codes: list[tuple[str, Severity, int]]   # most frequent first
    evaluations: list[dict] = field(default_factory=list)


class TelosService:
    """classifier, extractor and read_text can be replaced, so tests run
    without real PDFs and without Ollama. By default the classifier is loaded
    from data/private/classifier.joblib on first use and the extractor talks
    to $OLLAMA_HOST with $TELOS_MODEL."""

    def __init__(self, base_dir: Path, classifier: DocumentClassifier | None = None,
                 extractor: LLMExtractor | None = None,
                 read_text: Callable[[Path], str] = extract_text):
        self.base_dir = Path(base_dir)
        self.private_dir = self.base_dir / "data" / "private"
        self.uploads_dir = self.private_dir / "uploads"
        self.cache_dir = self.private_dir / "cache"
        self.eval_dir = self.private_dir / "eval"
        self.labels_path = self.private_dir / "labels.csv"
        self.classifier_path = self.private_dir / "classifier.joblib"
        self.inbox_dir = self.base_dir / "data" / "inbox"
        self.store = Store(self.private_dir / "telos.db")
        self._classifier = classifier
        self._extractor = extractor
        self._read_text = read_text

    @property
    def classifier(self) -> DocumentClassifier:
        if self._classifier is None:
            if not self.classifier_path.exists():
                raise ClassifierMissingError(str(self.classifier_path))
            self._classifier = DocumentClassifier.load(self.classifier_path)
        return self._classifier

    @property
    def extractor(self) -> LLMExtractor:
        if self._extractor is None:
            self._extractor = LLMExtractor()
        return self._extractor

    def llm_available(self) -> bool:
        """Is Ollama reachable? Orders and cached documents work without it."""
        return self.extractor.reachable()

    # ---------- queue ----------

    def add_document(self, data: bytes, file_name: str) -> tuple[DocumentRecord, bool]:
        """Save an uploaded PDF and queue it. Returns (record, created);
        the same content uploaded twice is only stored once."""
        if not data.startswith(b"%PDF"):
            raise NotAPdfError(file_name)
        name = Path(file_name).name                 # never trust a client path
        sha = hashlib.sha256(data).hexdigest()
        if (known := self.store.find_by_sha(sha)) is not None:
            return known, False
        target = self.uploads_dir / f"{sha[:12]}_{name}"
        if not target.exists():
            self.uploads_dir.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return self.store.add_document(name, target, sha)

    def import_folder(self, folder: Path | None = None) -> tuple[int, int]:
        """Queue every PDF of a folder (default data/inbox/) and move it to
        imported/ there. Returns (added, already known)."""
        folder = Path(folder) if folder else self.inbox_dir
        added = known = 0
        if not folder.is_dir():
            return 0, 0
        for path in sorted(p for p in folder.iterdir()
                           if p.is_file() and p.suffix.lower() == ".pdf"):
            try:
                _, created = self.add_document(path.read_bytes(), path.name)
            except NotAPdfError:
                continue
            added, known = added + created, known + (not created)
            (folder / "imported").mkdir(exist_ok=True)
            shutil.move(path, _free_name(folder / "imported" / path.name))
        return added, known

    def list_documents(self, status: Status | None = None,
                       document_type: str | None = None) -> list[DocumentRecord]:
        return self.store.list_documents(status, document_type)

    # ---------- processing ----------

    def recover(self) -> int:
        """At start: documents left in processing by a crash go back to the queue."""
        return self.store.reset_processing()

    def process_next(self) -> DocumentRecord | None:
        """Process the oldest queued document. Returns it with its new status,
        or None if the queue is empty. Never raises for a bad document: the
        outcome is stored as done, review (unsure classification) or failed
        with an error code. Afterwards all open invoices are matched again,
        since a new order or AB can change their result."""
        record = self.store.claim_next()
        if record is None:
            return None
        try:
            result = self._process(record)
        except NeedsReviewError as error:
            p = error.prediction
            self.store.save_processing(
                record.id, Status.REVIEW, error=NeedsReviewError.code,
                document_type=p.document_type.value if p else None,
                type_confidence=p.type_confidence if p else None,
                supplier=p.supplier if p else None,
                supplier_confidence=p.supplier_confidence if p else None)
            log.info("NEEDS_REVIEW %s", record.file_name)
        except Exception as error:
            code = _error_code(error)
            log.warning("%s %s: %r", code, record.file_name, error)
            self.store.save_processing(record.id, Status.FAILED, error=code)
        else:
            p, doc = result.prediction, result.document
            self.store.save_processing(
                record.id, Status.DONE,
                document_type=p.document_type.value, type_confidence=p.type_confidence,
                supplier=p.supplier, supplier_confidence=p.supplier_confidence,
                document_number=doc.document_number if doc else None,
                order_number=_order_number(doc),
                payload=doc.model_dump_json() if doc else None)
            log.info("PROCESSED %s", record.file_name)
            if doc is not None:
                self.rematch_open()
        return self.store.get_document(record.id)

    def retry_failed(self) -> int:
        """Queue every failed document again (e.g. once Ollama is reachable)."""
        failed = self.store.list_documents(Status.FAILED)
        for record in failed:
            self.store.requeue(record.id)
        return len(failed)

    def _process(self, record: DocumentRecord) -> ProcessedDocument:
        try:
            text = self._read_text(Path(record.path))
        except Exception as error:
            if isinstance(getattr(error, "code", None), str):   # e.g. NO_TEXT_LAYER
                raise
            raise _TextUnreadable() from error
        confirmed = None
        if record.confirmed and record.document_type and record.supplier:
            confirmed = Prediction(DocumentType(record.document_type), 1.0, record.supplier, 1.0)
        return process_text(text, record.file_name, self.classifier, self.extractor,
                            cache_dir=self.cache_dir, prediction=confirmed)

    # ---------- review ----------

    def review_queue(self) -> list[DocumentRecord]:
        return self.store.list_documents(Status.REVIEW)

    def known_suppliers(self) -> list[str]:
        """Suppliers from the training labels and from processed documents."""
        names = {d.supplier for d in self.store.list_documents() if d.supplier}
        if self.labels_path.exists():
            with self.labels_path.open(encoding="utf-8") as f:
                names |= {row["supplier"] for row in csv.DictReader(f) if row.get("supplier")}
        return sorted(names, key=str.lower)

    def confirm_label(self, doc_id: int, document_type: DocumentType, supplier: str,
                      retrain: bool = True) -> None:
        """A person confirms type and supplier: the document becomes a training
        example, the classifier is retrained, and the document is processed
        again with the confirmed values."""
        document_type = DocumentType(document_type)
        supplier = supplier.strip()
        if document_type is DocumentType.UNKNOWN or not supplier:
            raise InvalidLabelError(f"{document_type.value} / {supplier!r}")
        record = self._record(doc_id)
        add_label(self.labels_path, Path(record.path), document_type, supplier)
        self.store.confirm(doc_id, document_type.value, supplier)
        if retrain:
            self.retrain()

    def retrain(self) -> int:
        """Train the classifier on all labelled documents. Returns their number."""
        dataset = load_dataset(self.labels_path)
        classifier = train(dataset)
        classifier.save(self.classifier_path)
        self._classifier = classifier
        log.info("RETRAINED on %d documents", len(dataset))
        return len(dataset)

    # ---------- matching and approval ----------

    def invoices(self) -> list[InvoiceOverview]:
        return [InvoiceOverview(record, invoice, self.match_result(record.id),
                                self.store.get_approval(record.id))
                for record, invoice in self._documents(DocumentType.INVOICE)]

    def match_result(self, invoice_id: int) -> MatchResult | None:
        stored = self.store.get_match(invoice_id)
        return MatchResult.model_validate_json(stored.result) if stored else None

    def match(self, invoice_id: int) -> MatchResult:
        """Match an invoice against all stored orders, ABs, delivery notes and
        the quantities booked by other approved invoices; store the result."""
        result = match_invoice(self._invoice(invoice_id),
                               self.match_context(self.store.ledger(exclude_invoice=invoice_id)))
        self.store.save_match(invoice_id, result.model_dump_json(), result.approved)
        return result

    def rematch_open(self) -> int:
        """Match every invoice that is not approved yet. Returns how many."""
        approved = {a.invoice_id for a in self.store.list_approvals()}
        count = 0
        for record in self.store.list_documents(Status.DONE, DocumentType.INVOICE.value):
            if record.id in approved or not record.payload:
                continue
            try:
                self.match(record.id)
                count += 1
            except Exception:
                log.exception("MATCH_FAILED %s", record.file_name)
        return count

    def match_context(self, ledger: dict[LedgerKey, Decimal]) -> MatchContext:
        orders = {o.document_number: o for _, o in self._documents(DocumentType.PURCHASE_ORDER)}
        confirmations = {}
        for _, ab in self._documents(DocumentType.ORDER_CONFIRMATION):   # later AB wins
            confirmations[ab.order_number] = ab
        notes = {n.document_number: n for _, n in self._documents(DocumentType.DELIVERY_NOTE)}
        return MatchContext(orders=orders, confirmations=confirmations,
                            delivery_notes=notes, ledger=ledger)

    def approve(self, invoice_id: int, approved_by: str, comment: str | None = None,
                override: bool = False) -> MatchResult:
        """Approve and book in one transaction, matched again against the ledger
        at that moment. With errors only as override with a comment. The name of
        the approving person is always stored (as entered, there is no login)."""
        invoice = self._invoice(invoice_id)
        approved_by = approved_by.strip()
        if not approved_by:
            raise ApproverRequiredError(invoice_id)
        comment = (comment or "").strip() or None
        has_errors = not self.match(invoice_id).approved
        if has_errors and not override:
            raise ApprovalBlockedError(invoice_id)
        if has_errors and not comment:
            raise CommentRequiredError(invoice_id)
        results: list[MatchResult] = []

        def decide(ledger: dict[LedgerKey, Decimal]) -> dict[LedgerKey, Decimal]:
            result = match_invoice(invoice, self.match_context(ledger))
            if not result.approved and not (override and comment):
                raise ApprovalBlockedError(invoice_id)     # an error appeared meanwhile
            results.append(result)
            return _bookings(result)

        self.store.approve(invoice_id, decide, override=has_errors, comment=comment,
                           approved_by=approved_by)
        result = results[0]
        self.store.save_match(invoice_id, result.model_dump_json(), result.approved)
        return result

    def revoke(self, invoice_id: int) -> bool:
        """Withdraw an approval; the invoice is matched again (still open)."""
        revoked = self.store.revoke(invoice_id)
        if revoked:
            self.rematch_open()
        return revoked

    def approval(self, invoice_id: int) -> ApprovalRecord | None:
        return self.store.get_approval(invoice_id)

    # ---------- orders ----------

    def orders(self) -> list[OrderOverview]:
        """Every order with its AB, position status and the AB findings."""
        ledger = self.store.ledger()
        confirmations = {}
        for _, ab in self._documents(DocumentType.ORDER_CONFIRMATION):
            confirmations[ab.order_number] = ab
        overviews = []
        for record, order in self._documents(DocumentType.PURCHASE_ORDER):
            ab = confirmations.get(order.document_number)
            overviews.append(OrderOverview(
                record, order, ab, order_status(order, ab, ledger),
                match_confirmation(ab, order) if ab else []))
        return overviews

    # ---------- statistics ----------

    def statistics(self) -> Statistics:
        documents = self.store.list_documents()
        invoices = [d for d in documents
                    if d.status is Status.DONE and d.document_type == DocumentType.INVOICE.value]
        approvals = {a.invoice_id: a for a in self.store.list_approvals()}
        codes: Counter[tuple[str, Severity]] = Counter()
        ready = blocked = 0
        for record in invoices:
            result = self.match_result(record.id)
            if result is None:
                continue
            codes.update((f.code, f.severity) for f in result.findings)
            if record.id not in approvals:
                ready, blocked = ready + result.approved, blocked + (not result.approved)
        return Statistics(
            documents={s: sum(d.status is s for d in documents) for s in Status},
            invoices=len(invoices),
            approved=sum(1 for i in invoices if i.id in approvals),
            approved_with_override=sum(1 for i in invoices
                                       if i.id in approvals and approvals[i.id].override),
            ready=ready, blocked=blocked,
            finding_codes=[(code, sev, n) for (code, sev), n in codes.most_common()],
            evaluations=self._evaluations(),
        )

    def _evaluations(self) -> list[dict]:
        """Saved extraction evaluations (python -m telos eval-extraction)."""
        summaries = []
        for path in sorted(self.eval_dir.glob("*.json")) if self.eval_dir.is_dir() else []:
            try:
                summaries.append(json.loads(path.read_text(encoding="utf-8")))
            except ValueError:
                log.warning("EVAL_UNREADABLE %s", path.name)
        return summaries

    # ---------- viewing ----------

    def get_document(self, doc_id: int) -> DocumentRecord | None:
        return self.store.get_document(doc_id)

    def document_file(self, doc_id: int) -> bytes:
        """The original PDF as uploaded."""
        return Path(self._record(doc_id).path).read_bytes()

    def document_pages(self, doc_id: int, resolution: int = 110) -> list[bytes]:
        """Every page of the PDF as PNG."""
        return render_pages(Path(self._record(doc_id).path), resolution)

    def extracted_document(self, doc_id: int) -> Document | None:
        """What was read from the PDF, or None if not (yet) processed."""
        return _parse(self._record(doc_id))

    # ---------- helpers ----------

    def _record(self, doc_id: int) -> DocumentRecord:
        record = self.store.get_document(doc_id)
        if record is None:
            raise KeyError(doc_id)
        return record

    def _invoice(self, invoice_id: int) -> Invoice:
        document = _parse(self._record(invoice_id))
        if not isinstance(document, Invoice):
            raise NotAnInvoiceError(invoice_id)
        return document

    def _documents(self, document_type: DocumentType) -> list[tuple[DocumentRecord, Document]]:
        """Processed documents of one type with their extracted content, oldest first."""
        result = []
        for record in self.store.list_documents(Status.DONE, document_type.value):
            if (document := _parse(record)) is not None:
                result.append((record, document))
        return result


DOCUMENT_CLASSES: dict[str, type[Document]] = {
    "purchase_order": PurchaseOrder,
    "order_confirmation": OrderConfirmation,
    "invoice": Invoice,
    "delivery_note": DeliveryNote,
}


def _parse(record: DocumentRecord) -> Document | None:
    if not record.payload or record.document_type not in DOCUMENT_CLASSES:
        return None
    return DOCUMENT_CLASSES[record.document_type].model_validate_json(record.payload)


def _bookings(result: MatchResult) -> dict[LedgerKey, Decimal]:
    """MatchResult.bookings uses «order/position» keys; the ledger uses tuples."""
    return {tuple(key.split("/", 1)): quantity for key, quantity in result.bookings.items()}


def document_lines(document: Document) -> list[dict]:
    """All lines of a document as flat rows for a table. Invoice lines carry
    the order and delivery note of their block, charges come last."""
    def row(line: Line, order_number=None, delivery_note_number=None) -> dict:
        return {"order_number": order_number, "delivery_note_number": delivery_note_number,
                **line.model_dump(include={
                    "line_type", "position", "order_position", "supplier_article_number",
                    "description", "quantity", "unit", "unit_price", "price_unit",
                    "discount_percent", "net_amount"})}

    if isinstance(document, Invoice):
        rows = [row(line, b.order_number, b.delivery_note_number)
                for b in document.blocks for line in b.lines]
        return rows + [row(line) for line in document.charges]
    order_number = getattr(document, "order_number", None)
    return [row(line, order_number) for line in getattr(document, "lines", [])]


def sorted_findings(findings: list[Finding]) -> list[Finding]:
    """Errors before notices, then grouped by order and delivery note."""
    return sorted(findings, key=lambda f: (f.severity is not Severity.ERROR,
                                           f.order_number or "~", f.delivery_note_number or "",
                                           f.supplier_article_number or ""))


def missing_orders(result: MatchResult) -> list[str]:
    """Order numbers the invoice refers to that are not in the system yet."""
    return sorted({f.order_number for f in result.findings
                   if f.code == "ORDER_NOT_FOUND" and f.order_number})


class _TextUnreadable(Exception):
    code = "TEXT_UNREADABLE"


def _error_code(error: Exception) -> str:
    """Map an exception from processing to the code stored on the document."""
    code = getattr(error, "code", None)     # our errors carry a code (HTTPError: an int)
    if isinstance(code, str):
        return code
    if isinstance(error, OSError):          # URLError, timeout, connection refused
        return "LLM_UNAVAILABLE"
    if isinstance(error, ValueError):       # invalid JSON or schema from the LLM
        return "EXTRACTION_FAILED"
    return "PROCESSING_FAILED"


def _order_number(document) -> str | None:
    """Our order number: the document number of an order, the reference of an
    AB or delivery note, the single reference of a non-collective invoice."""
    if document is None:
        return None
    if document.document_type.value == "purchase_order":
        return document.document_number
    if isinstance(document, Invoice):
        numbers = {b.order_number for b in document.blocks}
        return numbers.pop() if len(numbers) == 1 else None
    return getattr(document, "order_number", None)

