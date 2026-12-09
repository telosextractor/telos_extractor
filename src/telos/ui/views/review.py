"""Prüfen: confirm type and supplier of unsure documents; the model learns."""

import streamlit as st

from telos.models import DocumentType
from telos.service import InvalidLabelError
from telos.ui.common import TYPE_LABEL, fmt, pdf_panel, service

TYPES = [DocumentType.PURCHASE_ORDER, DocumentType.ORDER_CONFIRMATION,
         DocumentType.INVOICE, DocumentType.DELIVERY_NOTE]
NEW_SUPPLIER = "Neuer Lieferant …"


def page() -> None:
    st.title("Prüfen")
    st.caption("Dokumente, bei denen Typ oder Lieferant unsicher erkannt wurden (unter 50 %). "
               "Nach dem Bestätigen lernt das Modell daraus, und das Dokument wird verarbeitet.")
    st.write("")

    queue = service().review_queue()
    if not queue:
        st.info("Nichts zu prüfen. Alle Dokumente wurden sicher erkannt.",
                icon=":material/task_alt:")
        return

    options = {d.id: d for d in queue}
    doc_id = st.selectbox(f"Dokument ({len(queue)} offen)", list(options),
                          format_func=lambda i: options[i].file_name)
    record = options[doc_id]

    left, right = st.columns([5, 4], gap="large")
    with left:
        pdf_panel(record.id, height=800)
    with right:
        st.markdown("**Vorschlag des Modells**")
        st.dataframe([
            {"Feld": "Typ", "Vorschlag": TYPE_LABEL.get(record.document_type, "–"),
             "Sicherheit": record.type_confidence},
            {"Feld": "Lieferant", "Vorschlag": fmt(record.supplier),
             "Sicherheit": record.supplier_confidence},
        ], column_config={"Sicherheit": st.column_config.ProgressColumn(
            "Sicherheit", min_value=0.0, max_value=1.0, format="percent")},
            hide_index=True, width="stretch")

        st.markdown("**Bestätigen**")
        suggested_type = DocumentType(record.document_type) if record.document_type else None
        document_type = st.selectbox(
            "Typ", TYPES, format_func=lambda t: TYPE_LABEL[t.value],
            index=TYPES.index(suggested_type) if suggested_type in TYPES else 0,
            key=f"type_{record.id}")
        suppliers = service().known_suppliers()
        choice = st.selectbox(
            "Lieferant", suppliers + [NEW_SUPPLIER],
            index=suppliers.index(record.supplier) if record.supplier in suppliers else 0,
            key=f"supplier_{record.id}")
        supplier = choice
        if choice == NEW_SUPPLIER:
            supplier = st.text_input("Name des neuen Lieferanten", key=f"new_{record.id}")

        if st.button("Bestätigen und neu trainieren", type="primary",
                     icon=":material/check:", disabled=not supplier.strip()):
            try:
                with st.spinner("Modell wird neu trainiert …"):
                    service().confirm_label(record.id, document_type, supplier)
            except InvalidLabelError:
                st.error("Typ und Lieferant angeben.")
                return
            st.toast(f"{record.file_name}: bestätigt, wird verarbeitet")
            st.rerun()
        st.caption("Das Training liest alle gelabelten PDFs neu und dauert einige Sekunden.")
