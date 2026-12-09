"""Auswertung: approval rate, most frequent finding codes, model comparison."""

import altair as alt
import streamlit as st

from telos.models import Severity
from telos.ui.common import SEVERITY_LABEL, STATUS_LABEL, message, service

# Status palette (reserved for state, always with legend and label)
SEVERITY_COLOR = {Severity.ERROR: "#dc3c3d", Severity.NOTICE: "#fbb315"}
GRID, AXIS, TEXT_SECONDARY = "#e7e7e7", "#c2c2c2", "#666666"


def page() -> None:
    st.title("Auswertung")
    st.caption("Kennzahlen aus den gespeicherten Abgleichen und den Extraktions-Evaluationen.")
    st.write("")

    stats = service().statistics()
    rate = f"{stats.approved / stats.invoices:.0%}" if stats.invoices else "–"
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Dokumente", sum(stats.documents.values()))
    c2.metric("Rechnungen", stats.invoices)
    c3.metric("Freigabequote", rate, help="Freigegebene ÷ verarbeitete Rechnungen")
    c4.metric("Davon trotz Fehler", stats.approved_with_override)
    st.caption(" · ".join(f"{STATUS_LABEL[s]}: {n}" for s, n in stats.documents.items())
               + f" · offen ohne Fehler: {stats.ready} · offen mit Fehlern: {stats.blocked}")

    st.write("")
    st.subheader("Häufigste Befunde")
    if stats.finding_codes:
        finding_chart(stats.finding_codes)
    else:
        st.caption("Noch keine abgeglichenen Rechnungen.")

    st.write("")
    st.subheader("Modellvergleich Extraktion")
    if stats.evaluations:
        model_table(stats.evaluations)
    else:
        st.caption("Keine Evaluationen in data/private/eval/ "
                   "(python -m telos eval-extraction).")


def finding_chart(codes: list[tuple[str, Severity, int]]) -> None:
    rows = [{"Meldung": message(code), "Code": code, "Art": SEVERITY_LABEL[sev], "Anzahl": n}
            for code, sev, n in codes]
    order = [r["Meldung"] for r in rows]
    chart = (
        alt.Chart(alt.Data(values=rows))
        .mark_bar(size=16, cornerRadiusTopRight=4, cornerRadiusBottomRight=4)
        .encode(
            y=alt.Y("Meldung:N", sort=order, title=None,
                    axis=alt.Axis(labelLimit=320, labelColor=TEXT_SECONDARY, domainColor=AXIS,
                                  ticks=False)),
            x=alt.X("Anzahl:Q", title="Anzahl",
                    axis=alt.Axis(tickMinStep=1, format="d", gridColor=GRID, domain=False,
                                  labelColor=TEXT_SECONDARY, titleColor=TEXT_SECONDARY)),
            color=alt.Color(
                "Art:N", title=None,
                scale=alt.Scale(domain=[SEVERITY_LABEL[s] for s in SEVERITY_COLOR],
                                range=list(SEVERITY_COLOR.values())),
                legend=alt.Legend(orient="top", labelColor=TEXT_SECONDARY)),
            tooltip=["Meldung:N", "Code:N", "Art:N", "Anzahl:Q"],
        )
        .properties(height=max(120, 34 * len(rows)))
        .configure_view(stroke=None)
    )
    st.altair_chart(chart, width="stretch")
    with st.expander("Als Tabelle"):
        st.dataframe(rows, hide_index=True, width="stretch")


def model_table(evaluations: list[dict]) -> None:
    rows = sorted(evaluations, key=lambda e: -(e.get("line_f1") or 0))
    share = {"min_value": 0.0, "max_value": 1.0, "format": "percent"}
    st.dataframe(
        [{
            "Modell": e.get("model"),
            "Zeilen-F1": e.get("line_f1"),
            "Kopffelder": e.get("header_accuracy"),
            "Zeilen Präzision": e.get("line_precision"),
            "Zeilen Recall": e.get("line_recall"),
            "Dauer (s)": e.get("seconds_total"),
            "Abbrüche": e.get("failed", 0),
            "Dokumente": e.get("documents"),
        } for e in rows],
        column_config={
            "Zeilen-F1": st.column_config.ProgressColumn("Zeilen-F1", **share),
            "Kopffelder": st.column_config.ProgressColumn("Kopffelder", **share),
            "Zeilen Präzision": st.column_config.NumberColumn(format="percent"),
            "Zeilen Recall": st.column_config.NumberColumn(format="percent"),
            "Dauer (s)": st.column_config.NumberColumn(format="%.0f"),
        },
        hide_index=True, width="stretch",
    )
    st.caption("Sortiert nach Zeilen-F1. Dauer leer: Antworten kamen aus dem Cache.")
