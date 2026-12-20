"""Regex baseline on synthetic layouts (no real documents in the repository)."""

import pytest

from telos.extraction.regex_baseline import NoProfileError, RegexExtractor, profile_for
from telos.models import DocumentType, Invoice

POSITIONS = """Rechnung
Kunden-Nr. Rechnungs-Nr. Währung Lieferanten-Nr.
0000001 9000001 CHF
Ihre Bestellung: 1 von 1
2600001 vom 01.10.2026
Unsere Lieferschein-Nr.
LS100
Bezeichnung Material-Nr. Einzelpreis Menge Gesamtpreis
Position 0010 / Ihre Position 1
STECKER 153324 2.28 20 45.60
Nettowarenwert CHF 45.60
Mehrwertsteuer 8.100 % Basis 45.60 Betrag 3.69
Gesamtpreis CHF 49.29
"""

DELIVERY = """Rechnung 7000001 5000 Ort, 31.10.2026
Lieferung Nr. VLS001
Ihre Referenz: 2600002 / Muster
270 735997 I-LMPH-DN13 12/10 Stk 22.90 40% 137.40 1
90040-100 Versand 1 Stk 15.00 Kostenlos 0.00 1
Positions-Nettototal ohne MWST CHF 137.40
8.1% MWST CHF 137.40 CHF 11.13
Gesamt-Total inkl. MWST CHF 148.53
"""


def test_profiles_are_chosen_by_layout_words():
    assert profile_for(POSITIONS) == "positions_material"
    assert profile_for(DELIVERY) == "delivery_lines_tax"
    assert profile_for("Rechnung ohne bekanntes Layout") is None


def test_positions_profile():
    inv = RegexExtractor().extract(POSITIONS, DocumentType.INVOICE, "x")
    assert isinstance(inv, Invoice) and inv.document_number == "9000001"
    assert [(b.order_number, b.delivery_note_number) for b in inv.blocks] == [("2600001", "LS100")]
    line = inv.blocks[0].lines[0]
    assert (line.supplier_article_number, str(line.quantity), str(line.net_amount)) == ("153324", "20.0", "45.6")
    assert str(inv.totals.gross_total) == "49.29"


def test_delivery_profile_reads_delivered_quantity():
    inv = RegexExtractor().extract(DELIVERY, DocumentType.INVOICE, "x")
    assert inv.document_number == "7000001"
    assert inv.blocks[0].order_number == "2600002"
    line = inv.blocks[0].lines[0]
    assert (line.supplier_article_number, str(line.quantity)) == ("735997", "10.0")
    assert "I-LMPH-DN13" in line.alternative_numbers


def test_unknown_layout_raises():
    with pytest.raises(NoProfileError):
        RegexExtractor().extract("Rechnung ohne bekanntes Layout", DocumentType.INVOICE, "x")
