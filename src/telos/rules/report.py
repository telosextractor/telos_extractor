"""Human-readable output. Texts are generated from codes here, never stored."""

from telos.models import Finding, MatchResult, Severity

MESSAGES = {
    "TOTAL_MISMATCH": "Summe der Zeilen ≠ Nettototal der Rechnung",
    "DOCUMENT_TOTAL_INCONSISTENT": "Netto + MwSt ≠ Bruttototal",
    "ORDER_NOT_FOUND": "Bestellung nicht gefunden",
    "ORDER_REFERENCE_MISSING": "Lieferblock ohne Bestellnummer",
    "HEADER_MISMATCH": "Lieferant oder Währung weicht ab",
    "LINE_NOT_ORDERED": "Artikel nicht bestellt",
    "CHARGE_NOT_CONFIRMED": "Nebenkosten weder bestellt noch bestätigt",
    "UNIT_NOT_COMPARABLE": "Einheit weicht ab, Menge/Preis nicht vergleichbar",
    "QUANTITY_OVER_ORDERED": "Mehr verrechnet als offen",
    "PARTIAL_QUANTITY": "Teilmenge verrechnet, Rest bleibt offen",
    "PRICE_MISMATCH": "Nettopreis ausserhalb Toleranz",
    "PRICE_CHANGED_BY_SUPPLIER": "Preis in AB anders als bestellt",
    "ORDER_LINE_OPEN": "Bestellposition noch nicht verrechnet",
    "DELIVERY_QUANTITY_MISMATCH": "Verrechnete ≠ gelieferte Menge",
    # processing of a single document (dashboard queue)
    "NEEDS_REVIEW": "Typ oder Lieferant unsicher, bitte bestätigen",
    "LLM_UNAVAILABLE": "Sprachmodell nicht erreichbar (Ollama)",
    "EXTRACTION_FAILED": "Antwort des Sprachmodells unbrauchbar",
    "TEXT_UNREADABLE": "PDF nicht lesbar",
    "NO_TEXT_LAYER": "Kein Text im PDF (Scan?)",
    "CLASSIFIER_MISSING": "Klassifikationsmodell fehlt (classifier.joblib)",
    "ORDER_PARSE_FAILED": "Bestellung nicht lesbar",
    "PROCESSING_FAILED": "Verarbeitung fehlgeschlagen",
}


def describe(f: Finding) -> str:
    parts = [MESSAGES.get(f.code, f.code)]
    if f.order_number:
        parts.append(f"Bestellung {f.order_number}")
    if f.supplier_article_number:
        parts.append(f"Artikel {f.supplier_article_number}")
    if f.expected is not None:
        parts.append(f"erwartet {f.expected}")
    if f.actual is not None:
        parts.append(f"ist {f.actual}")
    return " · ".join(parts)


def render(result: MatchResult) -> str:
    status = "FREIGABE" if result.approved else "MANUELLE PRÜFUNG"
    lines = [f"Rechnung {result.invoice_number}: {status}"]
    for severity, label in ((Severity.ERROR, "Fehler"), (Severity.NOTICE, "Hinweis")):
        for f in (f for f in result.findings if f.severity is severity):
            lines.append(f"  [{label}] {f.code}: {describe(f)}")
    return "\n".join(lines)
