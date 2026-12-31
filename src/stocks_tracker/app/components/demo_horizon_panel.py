"""Orientación de horizonte y elecciones del usuario en el panel Demo."""

import streamlit as st
from duckdb import TransactionException

from stocks_tracker.core.db import AlmacenOcupado, connect
from stocks_tracker.core.timeutils import utcnow
from stocks_tracker.toshi import demo_horizon


def render_demo_horizon():
    try:
        with connect(read_only=True) as conn:
            recommendations = demo_horizon.market_recommendations(conn, utcnow())
            binding, history = demo_horizon.selection_history(conn)
    except AlmacenOcupado:
        st.warning("Otra tarea está usando DuckDB. Recarga el panel para consultar el horizonte.")
        return

    st.caption("Modo planificación. Las preferencias guardadas sirven para preparar el ensayo de cada horizonte.")
    for column, (group, data) in zip(st.columns(2), recommendations.items(), strict=True):
        with column:
            st.subheader(group)
            fallback = "Esperar" if data["has_coverage"] else "Datos insuficientes"
            st.metric("Horizonte sugerido", demo_horizon.HORIZONS.get(data["horizon"], fallback))
            st.write(data["reason"])
            if data["day"] is not None:
                st.caption(f"Cierre diario · {data['day']:%d/%m/%Y} · {data['count']}/{data['universe']} activos")
                st.caption(f"Por encima de MM20 · {data['above_20']} · Tendencia alcista 20/50/200 · {data['long']}")

    if binding is None:
        st.info("La cuenta Demo debe estar vinculada para guardar una elección.")
        return
    revision, _, stock, crypto = history[0] if history else (0, None, None, None)
    labels = {None: "Sin elegir", **demo_horizon.HORIZONS}
    if revision:
        st.caption(f"Preferencia guardada · revisión {revision}")
    with st.form(f"demo_horizon_{revision}"):
        stock_choice = st.selectbox("Horizonte de acciones", list(labels),
                                    index=list(labels).index(stock), format_func=labels.__getitem__)
        crypto_choice = st.selectbox("Horizonte de cripto", list(labels),
                                     index=list(labels).index(crypto), format_func=labels.__getitem__)
        if st.form_submit_button("Guardar preferencia"):
            try:
                demo_horizon.save_selection(binding, revision, stock_choice, crypto_choice)
            except (AlmacenOcupado, TransactionException):
                st.warning("Otra tarea está escribiendo en la base. Vuelve a intentarlo.")
            except ValueError as exc:
                st.warning(str(exc))
            else:
                st.rerun()
    if history:
        with st.expander("Historial de preferencias"):
            st.dataframe([
                {"Revisión": rev, "Guardada (UTC)": stamp, "Acciones": labels[stocks], "Cripto": labels[coins]}
                for rev, stamp, stocks, coins in history
            ], hide_index=True)
