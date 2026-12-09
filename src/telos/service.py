"""Service layer: everything the dashboard calls. The UI renders, this decides.

So far: adding documents to the queue, listing them and processing the
queue. Review, matching and approval follow (see docs/dashboard-plan.md).
"""

import hashlib
import logging
from pathlib import Path
from typing import Callable

from telos.extraction.classifier import DocumentClassifier
from telos.extraction.llm_extractor import LLMExtractor
from telos.extraction.text import extract_text
from telos.models import Invoice
from telos.pipeline import NeedsReviewError, ProcessedDocument, process_text
from telos.store import DocumentRecord, Status, Store

log = logging.getLogger(__name__)


class NotAPdfError(ValueError):
    code = "NOT_A_PDF"


class ClassifierMissingError(RuntimeError):
    code = "CLASSIFIER_MISSING"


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
        self.classifier_path = self.private_dir / "classifier.joblib"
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
        with an error code."""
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
            raise _TextUnreadable() from error
        return process_text(text, record.file_name, self.classifier, self.extractor,
                            cache_dir=self.cache_dir)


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
