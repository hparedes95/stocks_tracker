"""Read-only display of the offline simulation projection."""
import json

import streamlit as st

from stocks_tracker.app.components.design import page_header
from stocks_tracker.backtest.toshi import report_path

page_header("Toshi Demo", section="Simulación")
st.caption("Simulación histórica local. Separada de Mi cartera. Sin acceso a eToro ni envío de órdenes.")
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
