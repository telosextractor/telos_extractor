"""Processing of a single document: text → classification → extraction.

Matching against other documents follows in rules/.
"""

from dataclasses import dataclass
from pathlib import Path

from telos.extraction.classifier import DocumentClassifier, Prediction
from telos.extraction.llm_extractor import LLMExtractor
from telos.extraction.order_parser import parse_order_text
from telos.extraction.text import extract_text
from telos.models import Document, DocumentType


class NeedsReviewError(Exception):
    """Classifier is not sure enough – a person has to confirm. Code: NEEDS_REVIEW."""

    code = "NEEDS_REVIEW"

    def __init__(self, message: str, prediction: Prediction | None = None):
        super().__init__(message)
        self.prediction = prediction    # the unsure suggestion, shown when reviewing


@dataclass
class ProcessedDocument:
    file: str
    prediction: Prediction
    document: Document | None

    def as_dict(self) -> dict:
        return {
            "file": self.file,
            "document_type": self.prediction.document_type.value,
            "type_confidence": round(self.prediction.type_confidence, 2),
            "supplier": self.prediction.supplier,
            "supplier_confidence": round(self.prediction.supplier_confidence, 2),
            "document": self.document.model_dump(mode="json") if self.document else None,
        }


def process_document(path: Path, classifier: DocumentClassifier,
                     extractor: LLMExtractor | None = None,
                     min_confidence: float = 0.5,
                     cache_dir: Path | None = None) -> ProcessedDocument:
    return process_text(extract_text(path), path.name, classifier, extractor,
                        min_confidence, cache_dir)


def process_text(text: str, name: str, classifier: DocumentClassifier,
                 extractor: LLMExtractor | None = None,
                 min_confidence: float = 0.5,
                 cache_dir: Path | None = None,
                 prediction: Prediction | None = None) -> ProcessedDocument:
    """Same as process_document, for text that was already read from the PDF.
    A given prediction (confirmed by a person) replaces the classifier."""
    if prediction is None:
        prediction = classifier.predict(text)
    if prediction.document_type is DocumentType.UNKNOWN or min(
            prediction.type_confidence, prediction.supplier_confidence) < min_confidence:
        raise NeedsReviewError(f"{name}: {prediction}", prediction)

    document = None
    if prediction.document_type is DocumentType.PURCHASE_ORDER:
        document = parse_order_text(text, source_file=name)
    elif extractor is not None:
        document = extractor.extract(text, prediction.document_type, prediction.supplier,
                                     name, cache_dir=cache_dir)
    return ProcessedDocument(name, prediction, document)


def collect_documents(folder: Path, classifier: DocumentClassifier,
                      extractor: LLMExtractor | None,
                      cache_dir: Path | None = None) -> list[ProcessedDocument]:
    """Process every PDF in a folder (orders always, others only with an extractor)."""
    results = []
    for path in sorted(p for p in folder.iterdir() if p.suffix.lower() == ".pdf"):
        results.append(process_document(path, classifier, extractor, min_confidence=0.0,
                                        cache_dir=cache_dir))
    return results
