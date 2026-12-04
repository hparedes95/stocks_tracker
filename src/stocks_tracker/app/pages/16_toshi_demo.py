"""Read-only display of the offline simulation projection."""
import json

import streamlit as st

from stocks_tracker.app.components.design import page_header
from stocks_tracker.backtest.toshi import report_path

page_header("Investigación BTC/ETH y replay", section="Investigación")
st.caption("Simulación histórica local. Separada de Mi cartera. Sin acceso a eToro ni envío de órdenes.")
try:
    crypto = json.loads(report_path().with_name("crypto-research.json").read_text(encoding="utf-8"))
except FileNotFoundError:
    crypto = None
except (OSError, ValueError):
    crypto = None
    st.warning("No se pudo leer el informe de investigación cripto.")
if isinstance(crypto, dict) and crypto.get("mode") == "crypto-research-no-orders":
    st.subheader("BTC y ETH · Investigación")
    st.caption(f"Cierres diarios UTC hasta {crypto['cutoff']}. Sin señales ejecutables ni órdenes.")
    st.dataframe(crypto["signals"], hide_index=True)

try:
    result = json.loads(report_path().read_text(encoding="utf-8"))
except FileNotFoundError:
    st.info("Aún no hay resultados de simulación.")
    st.stop()
except (OSError, ValueError):
    st.error("No se pudo leer el informe de simulación.")
    st.stop()
if not isinstance(result, dict) or result.get("mode") != "offline-demo-simulation":
    st.error("Formato de informe no admitido.")
    st.stop()

st.subheader("Estrategia y rendimiento")
st.write(result["strategy"], result["summary"]["status"])
st.json({"parameters": result["spec"], "summary": result["summary"],
         "max_order_eur": result["max_order_eur"]}, expanded=False)
if result["nav"]:
    st.line_chart(result["nav"], x="date", y=["nav_eur", "benchmark_eur"])
for label, key in (("Señales recibidas", "signals"), ("Decisiones de Toshi", "toshi_decisions"),
                   ("Operaciones simuladas", "operations"), ("Resultados del replay", "replay_decisions")):
    with st.expander(label):
        st.dataframe(result[key], hide_index=True)
with st.expander("Limitaciones"):
    for item in result["limitations"]:
        st.write(item)
