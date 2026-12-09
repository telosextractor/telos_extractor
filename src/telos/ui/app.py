"""Streamlit dashboard. Start: streamlit run src/telos/ui/app.py

Renders only; every decision comes from telos.service.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "src") not in sys.path:            # works without PYTHONPATH=src
    sys.path.insert(0, str(ROOT / "src"))

import streamlit as st  # noqa: E402

from telos.rules.report import MESSAGES  # noqa: E402
from telos.service import NotAPdfError, TelosService  # noqa: E402
from telos.store import Status  # noqa: E402
from telos.worker import Worker  # noqa: E402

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


CSS = """
<style>
#MainMenu, footer, [data-testid="stDecoration"] {visibility: hidden;}
.block-container {padding-top: 2.5rem; max-width: 1200px;}
h1 {font-weight: 600; letter-spacing: -0.02em; font-size: 1.75rem;}
[data-testid="stCaptionContainer"] {color: #6B7280;}
[data-testid="stMetric"] {
    border: 1px solid #E5E7EB; border-radius: 8px; padding: 0.9rem 1rem; background: #FFFFFF;
}
[data-testid="stMetricLabel"] p {
    font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.06em; color: #6B7280;
}
[data-testid="stMetricValue"] {font-weight: 600; font-size: 1.6rem;}
[data-testid="stFileUploaderDropzone"] {background: #F9FAFB; border: 1px dashed #D1D5DB;}
</style>
"""


@st.cache_resource
def service() -> TelosService:
    return TelosService(ROOT)


@st.cache_resource
def worker() -> Worker:
    """One background worker per server process, shared by all sessions."""
    return Worker(service()).start()


def inbox_page() -> None:
    st.title("Eingang")
    st.caption("PDFs hochladen. Sie werden in die Warteschlange gestellt und im Hintergrund verarbeitet.")
    st.write("")

    key = f"uploader_{st.session_state.get('upload_round', 0)}"
    files = st.file_uploader("PDFs hochladen", type=["pdf"], accept_multiple_files=True, key=key)
    if files:
        for f in files:
            try:
                record, created = service().add_document(f.getvalue(), f.name)
            except NotAPdfError:
                st.toast(f"{f.name}: keine PDF-Datei")
                continue
            st.toast(f"{record.file_name}: " + ("hinzugefügt" if created else "bereits vorhanden"))
        st.session_state["upload_round"] = st.session_state.get("upload_round", 0) + 1
        st.rerun()

    busy = any(d.status in (Status.QUEUED, Status.PROCESSING) for d in service().list_documents())
    st.fragment(document_list, run_every=2 if busy else None)(busy)


def document_list(was_busy: bool) -> None:
    """Refreshes itself every 2 s while documents wait or are processed."""
    documents = service().list_documents()
    busy = any(d.status in (Status.QUEUED, Status.PROCESSING) for d in documents)
    if was_busy and not busy:
        st.rerun(scope="app")                       # stop polling
    if not worker().alive:
        st.error("Die Hintergrundverarbeitung läuft nicht. Bitte die App neu starten.")
    counts = {s: sum(d.status is s for d in documents) for s in Status}
    cols = st.columns(len(Status))
    for col, s in zip(cols, Status):
        col.metric(STATUS_LABEL[s], counts[s])

    if counts[Status.FAILED]:
        if st.button(f"Fehlgeschlagene erneut versuchen ({counts[Status.FAILED]})",
                     icon=":material/refresh:"):
            service().retry_failed()
            st.rerun(scope="app")

    if not documents:
        st.caption("Noch keine Dokumente.")
        return
    st.write("")
    st.subheader("Dokumente")
    st.dataframe(
        [{
            "Datei": d.file_name,
            "Status": STATUS_LABEL[d.status],
            "Typ": TYPE_LABEL.get(d.document_type, "–") if d.document_type else "–",
            "Lieferant": d.supplier or "–",
            "Sicherheit": min(d.type_confidence, d.supplier_confidence)
            if d.type_confidence is not None and d.supplier_confidence is not None else None,
            "Hinweis": MESSAGES.get(d.error, d.error) if d.error else "",
            "Hinzugefügt": d.added_at.replace("T", " ")[:16],
        } for d in reversed(documents)],
        column_config={"Sicherheit": st.column_config.ProgressColumn(
            "Sicherheit", min_value=0.0, max_value=1.0, format="percent")},
        hide_index=True, width="stretch",
    )


def placeholder(title: str, text: str):
    def page() -> None:
        st.title(title)
        st.caption(f"In Arbeit: {text}")
    page.__name__ = f"page_{title.lower()}"
    return page


st.set_page_config(page_title="telos", page_icon=":material/description:", layout="wide")
st.markdown(CSS, unsafe_allow_html=True)
st.logo(ROOT / "src" / "telos" / "ui" / "logo.svg")
worker()                                            # starts once, keeps running
st.navigation([
    st.Page(inbox_page, title="Eingang", icon=":material/inbox:", default=True),
    st.Page(placeholder("Prüfen", "unsichere Dokumente bestätigen."),
            title="Prüfen", icon=":material/fact_check:"),
    st.Page(placeholder("Abgleich", "Ampel pro Rechnung, Befunde, Freigabe."),
            title="Abgleich", icon=":material/compare_arrows:"),
    st.Page(placeholder("Bestellungen", "bestellt · bestätigt · verrechnet · offen."),
            title="Bestellungen", icon=":material/inventory_2:"),
    st.Page(placeholder("Auswertung", "Modellvergleich, Fehlercodes, Freigabequote."),
            title="Auswertung", icon=":material/bar_chart:"),
]).run()
