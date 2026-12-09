"""Bestellungen: per position ordered · confirmed · invoiced · open."""

import streamlit as st

from telos.service import OrderOverview
from telos.ui.common import findings_table, fmt, pdf_panel, service


def page() -> None:
    st.title("Bestellungen")
    st.caption("Pro Position: bestellt, bestätigt (AB), verrechnet (freigegebene Rechnungen) "
               "und offen. Offen bezieht sich auf die bestätigte Menge, sonst auf die bestellte.")
    st.write("")

    orders = service().orders()
    if not orders:
        st.caption("Noch keine verarbeiteten Bestellungen.")
        return
    open_orders = sum(any(p.open > 0 for p in o.positions) for o in orders)
    c1, c2, c3 = st.columns(3)
    c1.metric("Bestellungen", len(orders))
    c2.metric("Mit offenen Positionen", open_orders)
    c3.metric("Ohne AB", sum(o.confirmation is None for o in orders))

    st.write("")
    rows = list(reversed(orders))
    table = st.dataframe(
        [{
            "Bestellung": o.order.document_number,
            "Lieferant": fmt(o.record.supplier),
            "Datum": o.order.document_date.strftime("%d.%m.%Y"),
            "AB": o.confirmation.document_number if o.confirmation else "–",
            "Positionen": len(o.positions),
            "Offen": sum(p.open > 0 for p in o.positions),
            "AB-Befunde": len(o.confirmation_findings),
        } for o in rows],
        hide_index=True, width="stretch",
        key="order_table", on_select="rerun", selection_mode="single-row",
    )
    if table.selection.rows:
        order_detail(rows[table.selection.rows[0]])
    else:
        st.caption("Bestellung anklicken, um die Positionen zu sehen.")


def order_detail(item: OrderOverview) -> None:
    st.divider()
    st.subheader(f"Bestellung {item.order.document_number}")
    st.caption(f"{fmt(item.record.supplier)} · "
               + (f"AB {item.confirmation.document_number}" if item.confirmation else "keine AB"))
    st.dataframe(
        [{
            "Pos.": fmt(p.position),
            "Artikelnr.": fmt(p.supplier_article_number),
            "Bezeichnung": p.description,
            "Einheit": fmt(p.unit),
            "Bestellt": str(p.ordered),
            "Bestätigt": fmt(p.confirmed),
            "Verrechnet": str(p.invoiced),
            "Offen": str(p.open),
        } for p in item.positions],
        hide_index=True, width="stretch", height=min(600, 38 + 35 * max(len(item.positions), 1)),
    )
    if item.confirmation is not None:
        st.markdown(f"**Befunde der AB** ({len(item.confirmation_findings)})")
        if item.confirmation_findings:
            findings_table(item.confirmation_findings)
        else:
            st.caption("AB stimmt mit der Bestellung überein.")
    with st.expander("PDF der Bestellung anzeigen"):
        pdf_panel(item.record.id, height=700)
