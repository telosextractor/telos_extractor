"""Streamlit dashboard. Start: streamlit run src/telos/ui/app.py

Navigation only; the pages live in telos/ui/views/, every decision comes
from telos.service.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "src") not in sys.path:            # works without PYTHONPATH=src
    sys.path.insert(0, str(ROOT / "src"))

import streamlit as st  # noqa: E402

from telos.ui.common import worker  # noqa: E402
from telos.ui.views import inbox, matching, orders, review, statistics  # noqa: E402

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


st.set_page_config(page_title="telos", page_icon=":material/description:", layout="wide")
st.markdown(CSS, unsafe_allow_html=True)
st.logo(ROOT / "src" / "telos" / "ui" / "logo.svg")
worker()                                            # starts once, keeps running
st.navigation([
    st.Page(inbox.page, title="Eingang", icon=":material/inbox:", default=True,
            url_path="eingang"),
    st.Page(review.page, title="Prüfen", icon=":material/fact_check:", url_path="pruefen"),
    st.Page(matching.page, title="Abgleich", icon=":material/compare_arrows:",
            url_path="abgleich"),
    st.Page(orders.page, title="Bestellungen", icon=":material/inventory_2:",
            url_path="bestellungen"),
    st.Page(statistics.page, title="Auswertung", icon=":material/bar_chart:",
            url_path="auswertung"),
]).run()
