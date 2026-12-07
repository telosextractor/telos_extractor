"""Streamlit dashboard. Start: streamlit run src/telos/ui/app.py

Renders only; every decision comes from telos.service.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "src") not in sys.path:            # works without PYTHONPATH=src
    sys.path.insert(0, str(ROOT / "src"))

import streamlit as st  # noqa: E402

from telos.service import NotAPdfError, TelosService  # noqa: E402
from telos.store import Status  # noqa: E402

STATUS_LABEL = {
    Status.QUEUED: "⏳ wartet",
    Status.PROCESSING: "⚙️ läuft",
    Status.DONE: "✅ fertig",
    Status.REVIEW: "🔍 Prüfen",
    Status.FAILED: "❌ Fehler",
}
TYPE_LABEL = {
    "purchase_order": "Bestellung",
    "order_confirmation": "AB",
    "invoice": "Rechnung",
    "delivery_note": "Lieferschein",
    "unknown": "unbekannt",
}


@st.cache_resource
def service() -> TelosService:
    return TelosService(ROOT)


def inbox_page() -> None:
    st.title("Eingang")
    st.caption("PDFs hochladen. Sie werden in die Warteschlange gestellt und im Hintergrund verarbeitet.")

    key = f"uploader_{st.session_state.get('upload_round', 0)}"
    files = st.file_uploader("PDFs hochladen", type=["pdf"], accept_multiple_files=True, key=key)
    if files:
        for f in files:
            try:
                record, created = service().add_document(f.getvalue(), f.name)
            except NotAPdfError:
                st.toast(f"{f.name}: keine PDF-Datei", icon="⚠️")
                continue
            st.toast(f"{record.file_name}: " + ("hinzugefügt" if created else "bereits vorhanden"))
        st.session_state["upload_round"] = st.session_state.get("upload_round", 0) + 1
        st.rerun()

    documents = service().list_documents()
    counts = {s: sum(d.status is s for d in documents) for s in Status}
    cols = st.columns(len(Status))
    for col, s in zip(cols, Status):
        col.metric(STATUS_LABEL[s], counts[s])

    if not documents:
        st.info("Noch keine Dokumente.")
        return
    st.dataframe(
        [{
            "Datei": d.file_name,
            "Status": STATUS_LABEL[d.status],
            "Typ": TYPE_LABEL.get(d.document_type, "–") if d.document_type else "–",
            "Lieferant": d.supplier or "–",
            "Sicherheit": min(d.type_confidence, d.supplier_confidence)
            if d.type_confidence is not None and d.supplier_confidence is not None else None,
            "Hinzugefügt": d.added_at.replace("T", " ")[:16],
        } for d in reversed(documents)],
        column_config={"Sicherheit": st.column_config.ProgressColumn(
            "Sicherheit", min_value=0.0, max_value=1.0, format="percent")},
        hide_index=True, use_container_width=True,
    )


def placeholder(title: str, text: str):
    def page() -> None:
        st.title(title)
        st.info(f"Kommt bald: {text}")
    page.__name__ = f"page_{title.lower()}"
    return page


st.set_page_config(page_title="telos", page_icon="📄", layout="wide")
st.navigation([
    st.Page(inbox_page, title="Eingang", icon="📥", default=True),
    st.Page(placeholder("Prüfen", "unsichere Dokumente bestätigen."), title="Prüfen", icon="🔍"),
    st.Page(placeholder("Abgleich", "Ampel pro Rechnung, Befunde, Freigabe."), title="Abgleich", icon="🚦"),
    st.Page(placeholder("Bestellungen", "bestellt · bestätigt · verrechnet · offen."),
            title="Bestellungen", icon="📦"),
    st.Page(placeholder("Auswertung", "Modellvergleich, Fehlercodes, Freigabequote."),
            title="Auswertung", icon="📊"),
]).run()
