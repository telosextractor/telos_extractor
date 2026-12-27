"""Abgleich: traffic light per invoice, findings, approval."""

import streamlit as st

from telos.service import (ApprovalBlockedError, ApproverRequiredError, CommentRequiredError,
                           InvoiceOverview, missing_orders, sorted_findings)
from telos.ui.common import (INVOICE_STATE, findings_table, fmt, fmt_date, pdf_panel,
                             service)

ALL_ORDERS = "Alle Bestellungen"


def page() -> None:
    st.title("Abgleich")
    st.caption("Jede Rechnung wird gegen Bestellungen, Auftragsbestätigungen und bereits "
               "freigegebene Mengen abgeglichen. Fehler verhindern die Freigabe, Hinweise nicht.")
    st.write("")

    invoices = service().invoices()
    states = [i.state for i in invoices]
    for col, state in zip(st.columns(4), ["ready", "blocked", "approved", "approved_override"]):
        col.metric(INVOICE_STATE[state][0], states.count(state))

    if not invoices:
        st.caption("Noch keine verarbeiteten Rechnungen.")
        return
    if st.button("Alle offenen neu abgleichen", icon=":material/sync:"):
        st.toast(f"{service().rematch_open()} Rechnungen abgeglichen")
        st.rerun()

    st.write("")
    rows = list(reversed(invoices))
    table = st.dataframe(
        [{
            "Status": INVOICE_STATE[i.state][0],
            "Rechnung": i.invoice.document_number,
            "Lieferant": fmt(i.record.supplier),
            "Datum": i.invoice.document_date.strftime("%d.%m.%Y"),
            "Netto": f"{i.invoice.totals.net_total} {i.invoice.currency}",
            "Bestellungen": len({b.order_number for b in i.invoice.blocks}),
            "Fehler": i.errors,
            "Hinweise": i.notices,
        } for i in rows],
        hide_index=True, width="stretch",
        key="invoice_table", on_select="rerun", selection_mode="single-row",
    )
    if table.selection.rows:
        invoice_detail(rows[table.selection.rows[0]])
    else:
        st.caption("Rechnung anklicken, um Befunde und Freigabe zu sehen.")


def invoice_detail(item: InvoiceOverview) -> None:
    invoice_id = item.record.id
    label, color, icon = INVOICE_STATE[item.state]
    st.divider()
    head, action = st.columns([4, 1])
    head.subheader(f"Rechnung {item.invoice.document_number}")
    head.badge(label, color=color, icon=icon)
    if action.button("Neu abgleichen", icon=":material/sync:", disabled=item.approval is not None,
                     help="Nur für noch nicht freigegebene Rechnungen"):
        service().match(invoice_id)
        st.rerun()

    result = item.result
    if result is None:
        st.info("Noch nicht abgeglichen.")
        return

    missing = missing_orders(result)
    if missing:
        st.warning(f"{len(missing)} Bestellung(en) fehlen im System: {', '.join(missing)}. "
                   "Bitte im Eingang hochladen, danach wird automatisch neu abgeglichen.",
                   icon=":material/upload_file:")

    findings = sorted_findings(result.findings)
    if findings:
        orders = sorted({f.order_number for f in findings if f.order_number})
        if len(orders) > 1:
            choice = st.selectbox("Bestellung", [ALL_ORDERS] + orders, key=f"filter_{invoice_id}")
            if choice != ALL_ORDERS:
                findings = [f for f in findings if f.order_number == choice]
        st.markdown(f"**Befunde** ({item.errors} Fehler, {item.notices} Hinweise)")
        findings_table(findings)
    else:
        st.success("Keine Befunde.", icon=":material/check_circle:")

    approval_section(item)

    if result.bookings:
        with st.expander(f"Mengen, die bei Freigabe gebucht werden ({len(result.bookings)})"):
            st.dataframe([{"Bestellung / Position": k, "Menge": str(v)}
                          for k, v in result.bookings.items()], hide_index=True, width="stretch")
    with st.expander("PDF anzeigen"):
        pdf_panel(invoice_id, height=700)


def approval_section(item: InvoiceOverview) -> None:
    invoice_id = item.record.id
    st.markdown("**Freigabe**")
    if item.approval is not None:
        text = f"Freigegeben am {fmt_date(item.approval.approved_at)} (UTC)"
        if item.approval.approved_by:
            text += f" von {item.approval.approved_by}"
        if item.approval.override:
            text += " trotz Fehler"
        if item.approval.comment:
            text += f". Kommentar: {item.approval.comment}"
        st.info(text, icon=":material/task_alt:")
        if st.button("Freigabe zurücknehmen", icon=":material/undo:", key=f"revoke_{invoice_id}"):
            service().revoke(invoice_id)
            st.toast("Freigabe zurückgenommen, Buchungen entfernt")
            st.rerun()
        return

    has_errors = item.errors > 0
    override = False
    if has_errors:
        override = st.checkbox("Trotz Fehler freigeben", key=f"override_{invoice_id}")
    comment = st.text_area("Kommentar" + (" (Pflicht bei Freigabe trotz Fehler)" if has_errors
                                          else " (optional)"),
                           key=f"comment_{invoice_id}")
    # Remembered for the next invoice of this session under a key without widget
    approved_by = st.text_input("Freigegeben durch", value=st.session_state.get("approver", ""),
                                key=f"approver_{invoice_id}", placeholder="Name")
    todo = [text for text, needed in (
        ("Häkchen «Trotz Fehler freigeben»", has_errors and not override),
        ("Kommentar", has_errors and not comment.strip()),
        ("Name bei «Freigegeben durch»", not approved_by.strip())) if needed]
    if todo:
        st.caption("Für die Freigabe fehlt noch: " + ", ".join(todo))
    if st.button("Freigeben", type="primary", icon=":material/done_all:", disabled=bool(todo),
                 key=f"approve_{invoice_id}"):
        try:
            service().approve(invoice_id, approved_by, comment=comment, override=override)
        except ApprovalBlockedError:
            st.error("Die Rechnung hat Fehler. Freigabe nur mit «Trotz Fehler freigeben».")
            return
        except CommentRequiredError:
            st.error("Bei Freigabe trotz Fehler ist ein Kommentar Pflicht.")
            return
        except ApproverRequiredError:
            st.error("Bitte angeben, wer die Rechnung freigibt.")
            return
        st.session_state["approver"] = approved_by.strip()
        st.toast(f"Rechnung {item.invoice.document_number} freigegeben, Mengen gebucht")
        st.rerun()
