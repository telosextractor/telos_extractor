"""ML classifier: document type and supplier from the PDF text.

Two TF-IDF + logistic regression models. Only letters are used as tokens,
so the models learn words, not document-specific numbers.

Confounder: two documents of the same supplier look alike even when one is
an order confirmation and the other an invoice. Left alone, the type model
learns «which supplier layout» instead of «which document type». Therefore
the vocabularies are split by how many suppliers use a word:

- type model: only words used by at least `min_type_suppliers` suppliers
  (e.g. «Rechnung», «Auftragsbestätigung», «Bestellung»)
- supplier model: only words used by exactly one supplier
  (names, addresses, bank details)
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import joblib
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline, make_pipeline

from telos.models import DocumentType

WORD_TOKENS = r"(?u)\b[^\W\d_]{3,}\b"


def _make_model(vocabulary: list[str]) -> Pipeline:
    return make_pipeline(
        TfidfVectorizer(token_pattern=WORD_TOKENS, sublinear_tf=True, vocabulary=vocabulary),
        LogisticRegression(max_iter=2000, class_weight="balanced", C=10),
    )


def _suppliers_per_word(texts: list[str], suppliers: list[str]) -> dict[str, set[str]]:
    pattern = re.compile(WORD_TOKENS)
    result: dict[str, set[str]] = defaultdict(set)
    for text, supplier in zip(texts, suppliers):
        for word in set(pattern.findall(text.lower())):
            result[word].add(supplier)
    return result


@dataclass
class Prediction:
    document_type: DocumentType
    type_confidence: float
    supplier: str
    supplier_confidence: float


class DocumentClassifier:
    def __init__(self, min_type_confidence: float = 0.4, min_type_suppliers: int = 2):
        self.min_type_confidence = min_type_confidence
        self.min_type_suppliers = min_type_suppliers
        self.type_model: Pipeline | None = None
        self.supplier_model: Pipeline | None = None

    def fit(self, texts: list[str], types: list[DocumentType], suppliers: list[str]):
        usage = _suppliers_per_word(texts, suppliers)
        shared = sorted(w for w, s in usage.items() if len(s) >= self.min_type_suppliers)
        specific = sorted(w for w, s in usage.items() if len(s) == 1)
        self.type_model = _make_model(shared).fit(texts, [t.value for t in types])
        self.supplier_model = _make_model(specific).fit(texts, suppliers)
        return self

    def predict(self, text: str) -> Prediction:
        doc_type, type_conf = _best(self.type_model, text)
        supplier, supplier_conf = _best(self.supplier_model, text)
        if type_conf < self.min_type_confidence:
            doc_type = DocumentType.UNKNOWN.value
        return Prediction(DocumentType(doc_type), type_conf, supplier, supplier_conf)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(self, path)

    @staticmethod
    def load(path: Path) -> "DocumentClassifier":
        return joblib.load(path)


def _best(model: Pipeline, text: str) -> tuple[str, float]:
    probabilities = model.predict_proba([text])[0]
    index = probabilities.argmax()
    return model.classes_[index], float(probabilities[index])
