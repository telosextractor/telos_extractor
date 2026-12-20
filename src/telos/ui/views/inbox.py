"""Eingang: upload, inbox folder, queue status and document viewer."""

import streamlit as st

from telos.service import NotAPdfError
from telos.store import Status
from telos.ui.common import (STATUS_LABEL, document_detail, fmt_date, llm_available, message,
                             service, type_label, worker)


def page() -> None:
    st.title("Eingang")
    st.caption("PDFs hochladen. Sie werden in die Warteschlange gestellt und im Hintergrund "
               "verarbeitet.")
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

    if st.button("Eingangsordner übernehmen", icon=":material/drive_folder_upload:",
                 help="Alle PDFs aus data/inbox/ in die Warteschlange stellen"):
        added, known = service().import_folder()
        st.toast(f"{added} neu, {known} bereits vorhanden" if added or known
                 else "Keine PDFs in data/inbox/")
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
    if not llm_available():
        st.warning("Ollama ist nicht erreichbar. Bestellungen und bereits gelesene Dokumente "
                   "funktionieren weiterhin, neue Lieferantendokumente schlagen fehl.",
                   icon=":material/cloud_off:")
    counts = {s: sum(d.status is s for d in documents) for s in Status}
    for col, s in zip(st.columns(len(Status)), Status):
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
    rows = list(reversed(documents))
    table = st.dataframe(
        [{
            "Datei": d.file_name,
            "Status": STATUS_LABEL[d.status],
            "Typ": type_label(d.document_type),
            "Lieferant": d.supplier or "–",
            "Sicherheit": min(d.type_confidence, d.supplier_confidence)
            if d.type_confidence is not None and d.supplier_confidence is not None else None,
            "Hinweis": message(d.error),
            "Hinzugefügt": fmt_date(d.added_at),
        } for d in rows],
        column_config={"Sicherheit": st.column_config.ProgressColumn(
            "Sicherheit", min_value=0.0, max_value=1.0, format="percent")},
        hide_index=True, width="stretch",
        key="documents_table", on_select="rerun", selection_mode="single-row",
    )
    selected = table.selection.rows
    if selected:
        document_detail(rows[selected[0]].id)
    else:
        st.caption("Zeile anklicken, um das Dokument anzuzeigen.")
