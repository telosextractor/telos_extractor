"""Synthetic texts only – real documents never enter the repository."""

from telos.extraction.classifier import DocumentClassifier
from telos.models import DocumentType

DOCS = [
    ("Bestellung Bestelldatum Liefertermin Alpha Metall Seestrasse", DocumentType.PURCHASE_ORDER, "alpha"),
    ("Bestellung Bestelldatum Liefertermin Beta Kunststoff Bergweg", DocumentType.PURCHASE_ORDER, "beta"),
    ("Auftragsbestätigung Ihre Bestellung Alpha Metall Seestrasse", DocumentType.ORDER_CONFIRMATION, "alpha"),
    ("Auftragsbestätigung Ihre Bestellung Beta Kunststoff Bergweg", DocumentType.ORDER_CONFIRMATION, "beta"),
    ("Rechnung Lieferschein Zahlbar netto Alpha Metall Seestrasse", DocumentType.INVOICE, "alpha"),
    ("Rechnung Lieferschein Zahlbar netto Beta Kunststoff Bergweg", DocumentType.INVOICE, "beta"),
]


def _model():
    return DocumentClassifier(min_type_confidence=0.0).fit(
        [d[0] for d in DOCS], [d[1] for d in DOCS], [d[2] for d in DOCS])


def test_type_ignores_supplier_words():
    p = _model().predict("Rechnung Zahlbar netto Gamma Holz Waldweg")
    assert p.document_type is DocumentType.INVOICE


def test_supplier_uses_supplier_words():
    p = _model().predict("Auftragsbestätigung Beta Kunststoff Bergweg")
    assert p.supplier == "beta"


def test_low_confidence_gives_unknown():
    model = DocumentClassifier(min_type_confidence=0.99).fit(
        [d[0] for d in DOCS], [d[1] for d in DOCS], [d[2] for d in DOCS])
    assert model.predict("völlig anderer Text").document_type is DocumentType.UNKNOWN
