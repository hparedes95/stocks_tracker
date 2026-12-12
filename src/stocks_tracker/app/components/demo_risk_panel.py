"""Controles de riesgo Demo para la página de Toshi."""

import streamlit as st
from duckdb import TransactionException

from stocks_tracker.core.db import AlmacenOcupado, connect
from stocks_tracker.toshi import demo_dispatch, demo_risk


def render_demo_risk():
    try:
        with connect(read_only=True) as db:
            risk = demo_risk.read(db)
            if risk:
                risk_history = db.execute("""
                    SELECT revision, changed_at, limits FROM toshi_demo_risk_history
                    WHERE binding = ? ORDER BY revision DESC
                """, [risk[0]]).fetchall()
                pending_usd, unknown_reserves = db.execute("""
                    SELECT coalesce(sum((raw::JSON->'order'->>'usd')::DOUBLE
                        * coalesce((raw::JSON->'order'->>'leverage')::INTEGER, 1)
                        + (raw::JSON->>'cost_reserve_usd')::DOUBLE), 0),
                        count(*) FILTER (WHERE (raw::JSON->>'cost_reserve_usd') IS NULL)
                    FROM orders WHERE mode = ? AND status IN ('queued', 'claimed', 'acknowledged')
                        AND (raw::JSON->'order'->>'action') IN ('BUY', 'SELL')
                """, [demo_dispatch.MODE]).fetchone()
    except AlmacenOcupado:
        st.warning("Otra tarea está usando la base. Recarga el panel para consultar el riesgo.")
        return

    if risk is None:
        st.info("Los límites aparecerán después del primer ciclo Demo con una cartera conciliada.")
    else:
        binding, ceiling_raw, applied_revision, _, equity, committed, available, observed_at = risk
        ceiling = demo_risk.Limits.model_validate_json(ceiling_raw)
        labels = {
            "max_risk_per_trade_pct": "Riesgo por operación (%)",
            "max_position_pct": "Máximo por posición (%)",
            "max_daily_loss_pct": "Pérdida máxima diaria (%)",
            "max_drawdown_pct": "Caída máxima desde el pico (%)",
        }
        revision = risk_history[0][0] if risk_history else 0
        requested = demo_risk.Limits.model_validate_json(risk_history[0][2]) if risk_history else ceiling
        applied = next((demo_risk.Limits.model_validate_json(raw)
                        for rev, _, raw in risk_history if rev == applied_revision), ceiling)
        if revision != applied_revision:
            st.info(f"Revisión {revision} pendiente. Sigue vigente la revisión {applied_revision}.")
        else:
            st.caption(f"Revisión activa · {applied_revision}")
        st.caption("Los límites del operador siguen aplicándose como máximos.")
        st.dataframe([
            {"Límite": label, "Activo (%)": min(getattr(applied, name), getattr(ceiling, name)),
             "Máximo (%)": getattr(ceiling, name)}
            for name, label in labels.items()
        ], hide_index=True)
        if applied.capital_usd is not None and equity is not None:
            capital_col, committed_col, available_col, pnl_col = st.columns(4)
            capital_col.metric("Capital asignado", f"{applied.capital_usd:,.2f} USD")
            committed_col.metric("Capital comprometido",
                                 "Sin verificar" if unknown_reserves else f"{committed + pending_usd:,.2f} USD")
            available_col.metric("Capacidad de capital",
                                 "Sin verificar" if unknown_reserves else f"{max(0, available - pending_usd):,.2f} USD")
            pnl_col.metric("Resultado del ensayo", f"{equity - applied.capital_usd:+,.2f} USD")
            st.caption(f"Último cálculo · {observed_at:%Y-%m-%d %H:%M:%S} UTC")
        if ceiling.capital_usd is None:
            with st.form(f"toshi_demo_risk_{revision}"):
                capital = st.number_input("Capital asignado a Toshi (USD)", min_value=0.01,
                                          max_value=1e12, value=requested.capital_usd,
                                          step=100.0, format="%.2f")
                percentages = {
                    name: st.number_input(label, min_value=min(0.01, getattr(ceiling, name)),
                                          max_value=getattr(ceiling, name),
                                          value=min(getattr(requested, name), getattr(ceiling, name)),
                                          step=0.1, format="%.4f")
                    for name, label in labels.items()
                }
                st.caption("Al aplicar, las entradas en cola se vuelven a evaluar con los nuevos límites.")
                if st.form_submit_button("Aplicar riesgo Demo"):
                    try:
                        demo_risk.save(demo_risk.Limits(capital_usd=capital, **percentages), revision, binding)
                    except (AlmacenOcupado, TransactionException):
                        st.warning("Otra tarea está escribiendo en la base. Vuelve a intentarlo.")
                    except ValueError as exc:
                        st.warning(str(exc))
                    else:
                        st.rerun()
        else:
            st.caption("La política fija del operador está activa. La edición requiere la política dinámica Demo.")
        if risk_history:
            with st.expander("Historial de cambios"):
                st.dataframe([
                    {"Revisión": rev, "Guardada (UTC)": stamp, "Capital (USD)": limits.capital_usd,
                     **{label: getattr(limits, name) for name, label in labels.items()}}
                    for rev, stamp, raw in risk_history
                    for limits in [demo_risk.Limits.model_validate_json(raw)]
                ], hide_index=True)
