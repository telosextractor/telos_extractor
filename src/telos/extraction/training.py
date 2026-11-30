"""Training data and evaluation for the classifier.

Labels live in a CSV next to the real documents (data/private/labels.csv,
never committed) with the columns: file, document_type, supplier.
"""

import csv
from dataclasses import dataclass
from pathlib import Path

from telos.extraction.classifier import DocumentClassifier
from telos.extraction.text import extract_text
from telos.models import DocumentType


@dataclass
class LabelledDocument:
    path: Path
    text: str
    document_type: DocumentType
    supplier: str


def load_dataset(labels_csv: Path) -> list[LabelledDocument]:
    base = labels_csv.parent
    with labels_csv.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return [
        LabelledDocument(
            path=base / row["file"],
            text=extract_text(base / row["file"]),
            document_type=DocumentType(row["document_type"]),
            supplier=row["supplier"],
        )
        for row in rows
    ]


def train(dataset: list[LabelledDocument]) -> DocumentClassifier:
    return DocumentClassifier().fit(
        [d.text for d in dataset],
        [d.document_type for d in dataset],
        [d.supplier for d in dataset],
    )


@dataclass
class EvaluationRow:
    file: str
    true_type: str
    predicted_type: str
    type_confidence: float
    true_supplier: str
    predicted_supplier: str
    supplier_confidence: float


def leave_one_out(dataset: list[LabelledDocument], unseen_supplier: bool = False) -> list[EvaluationRow]:
    """Train on all documents but one, predict the held-out one, repeat.

    unseen_supplier=True also removes all other documents of the held-out
    supplier from training: «does the type model work for a new supplier?».
    The supplier prediction is meaningless in that mode.
    """
    rows = []
    for i, held_out in enumerate(dataset):
        training = [d for j, d in enumerate(dataset)
                    if j != i and not (unseen_supplier and d.supplier == held_out.supplier)]
        model = train(training)
        p = model.predict(held_out.text)
        rows.append(EvaluationRow(
            held_out.path.name,
            held_out.document_type.value, p.document_type.value, p.type_confidence,
            held_out.supplier, p.supplier, p.supplier_confidence,
        ))
    return rows


def add_label(labels_csv: Path, pdf: Path, document_type: DocumentType, supplier: str) -> Path:
    """Human-in-the-loop: store a confirmed document as new training example."""
    import shutil
    target = labels_csv.parent / pdf.name
    if pdf.resolve() != target.resolve():
        shutil.copy2(pdf, target)
    is_new = not labels_csv.exists()
    with labels_csv.open("a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if is_new:
            writer.writerow(["file", "document_type", "supplier"])
        writer.writerow([target.name, document_type.value, supplier])
    return target
