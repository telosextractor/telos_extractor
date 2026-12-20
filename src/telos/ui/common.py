"""Shared pieces of the dashboard: the service, the worker, labels and the
document viewer. Renders only; decisions come from telos.service."""

from pathlib import Path

import streamlit as st

from telos.models import Finding, Severity
from telos.rules.report import MESSAGES
from telos.service import TelosService, document_lines
from telos.store import Status
from telos.worker import Worker

ROOT = Path(__file__).resolve().parents[3]

STATUS_LABEL = {
    Status.QUEUED: "Wartet",
    Status.PROCESSING: "In Arbeit",
    Status.DONE: "Fertig",
    Status.REVIEW: "Zu prüfen",
    Status.FAILED: "Fehler",
}
TYPE_LABEL = {
    "purchase_order": "Bestellung",
    "order_confirmation": "AB",
    "invoice": "Rechnung",
    "delivery_note": "Lieferschein",
    "unknown": "unbekannt",
}
SEVERITY_LABEL = {Severity.ERROR: "Fehler", Severity.NOTICE: "Hinweis"}
INVOICE_STATE = {               # state from InvoiceOverview → (label, badge color, icon)
    "ready": ("Freigabe möglich", "green", ":material/check_circle:"),
    "blocked": ("Manuelle Prüfung", "red", ":material/error:"),
    "approved": ("Freigegeben", "blue", ":material/task_alt:"),
    "approved_override": ("Freigegeben trotz Fehler", "orange", ":material/warning:"),
    "unmatched": ("Nicht abgeglichen", "gray", ":material/hourglass_empty:"),
}
LINE_TYPE_LABEL = {"article": "Artikel", "charge": "Nebenkosten", "discount": "Rabatt"}
LINE_COLUMNS = {                        # key from document_lines → column title
    "order_number": "Bestellung",
    "delivery_note_number": "Lieferschein",
    "position": "Pos.",
    "order_position": "Best.-Pos.",
    "line_type": "Art",
    "supplier_article_number": "Artikelnr.",
    "description": "Bezeichnung",
    "quantity": "Menge",
    "unit": "Einheit",
    "unit_price": "Preis",
    "price_unit": "pro",
    "discount_percent": "Rabatt %",
    "net_amount": "Betrag",
}


@st.cache_resource
def service() -> TelosService:
    return TelosService(ROOT)


@st.cache_resource
def worker() -> Worker:
    """One background worker per server process, shared by all sessions."""
    return Worker(service()).start()


@st.cache_data(ttl=15, show_spinner=False)
def llm_available() -> bool:
    return service().llm_available()


def fmt(value) -> str:
    return "–" if value is None or value == "" else str(value)


def fmt_date(value: str) -> str:
    """ISO timestamp (UTC) → «2026-12-09 14:39»."""
    return value.replace("T", " ")[:16]


def type_label(document_type: str | None) -> str:
    return TYPE_LABEL.get(document_type, "–") if document_type else "–"


def message(code: str | None) -> str:
    return MESSAGES.get(code, code) if code else ""


@st.cache_data(max_entries=20, show_spinner="Seiten werden geladen …")
def page_images(doc_id: int, sha256: str) -> list[bytes]:     # sha256: cache key only
    return service().document_pages(doc_id)


def pdf_panel(doc_id: int, height: int = 900) -> None:
    """Download button and every page of the original PDF."""
    record = service().get_document(doc_id)
    if record is None:
        return
    st.download_button("Original herunterladen", service().document_file(doc_id),
                       file_name=record.file_name, mime="application/pdf",
                       icon=":material/download:", key=f"download_{doc_id}")
    with st.container(height=height, border=True):
        for png in page_images(doc_id, record.sha256):
            st.image(png, width="stretch")


def facts_table(facts: dict[str, str]) -> None:
    st.dataframe([{"Feld": k, "Wert": v} for k, v in facts.items()],
                 hide_index=True, width="stretch")


def lines_table(document) -> None:
    """Positions of an extracted document; empty columns are left out."""
    lines = document_lines(document)
    st.markdown(f"**Positionen** ({len(lines)})")
    used = [k for k in LINE_COLUMNS if any(line.get(k) not in (None, "") for line in lines)]
    st.dataframe(
        [{LINE_COLUMNS[k]: LINE_TYPE_LABEL.get(line[k], line[k]) if k == "line_type"
          else ("" if line[k] is None else str(line[k])) for k in used} for line in lines],
        hide_index=True, width="stretch", height=min(600, 38 + 35 * max(len(lines), 1)),
    )


def findings_table(findings: list[Finding], height: int | None = None) -> None:
    st.dataframe(
        [{
            "Art": SEVERITY_LABEL[f.severity],
            "Meldung": message(f.code),
            "Bestellung": fmt(f.order_number),
            "Lieferschein": fmt(f.delivery_note_number),
            "Artikel": fmt(f.supplier_article_number),
            "Soll": fmt(f.expected),
            "Ist": fmt(f.actual),
        } for f in findings],
        hide_index=True, width="stretch",
        height=height or min(600, 38 + 35 * max(len(findings), 1)),
    )


def document_detail(doc_id: int) -> None:
    """PDF on the left, what was read from it on the right."""
    record = service().get_document(doc_id)
    if record is None:
        return
    st.divider()
    st.subheader(record.file_name)
    left, right = st.columns([5, 6], gap="large")
    with left:
        pdf_panel(doc_id)
    with right:
        document = service().extracted_document(doc_id)
        facts = {
            "Status": STATUS_LABEL[record.status],
            "Typ": type_label(record.document_type),
            "Lieferant": fmt(record.supplier),
            "Belegnummer": fmt(record.document_number),
            "Bestellung": fmt(record.order_number),
        }
        if document is not None:
            facts["Belegdatum"] = document.document_date.strftime("%d.%m.%Y")
            facts["Währung"] = document.currency
            totals = getattr(document, "totals", None)
            if totals is not None:
                facts["Netto"] = fmt(totals.net_total)
                facts["MwSt"] = fmt(totals.vat_amount)
                facts["Brutto"] = fmt(totals.gross_total)
        if record.error:
            facts["Hinweis"] = message(record.error)
        facts_table(facts)
        if document is None:
            st.caption("Noch keine extrahierten Daten.")
        else:
            lines_table(document)
