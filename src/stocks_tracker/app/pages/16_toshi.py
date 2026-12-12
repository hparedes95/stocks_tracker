"""Panel de Toshi."""

import os
from datetime import UTC, datetime

import streamlit as st
from duckdb import TransactionException

from stocks_tracker.app.components.design import page_header
from stocks_tracker.app.runtime_reads import prepare_schema
from stocks_tracker.core.db import AlmacenOcupado, connect
from stocks_tracker.toshi import demo_cycle, demo_dispatch, demo_risk
from stocks_tracker.toshi.demo_market import EtoroDemoMarket


def read_demo_positions():
    policy = demo_cycle.configured_policy()
    market = EtoroDemoMarket(
        os.environ["TOSHI_ETORO_APP_KEY"], os.environ["TOSHI_ETORO_USER_KEY"],
        account_id=policy.account_id, customer_id=policy.customer_id,
    )
    portfolio = market.portfolio()
    if portfolio is None:
        return None
    names = {instrument_id: ticker for ticker, instrument_id in policy.instruments.items()}
    return datetime.now(UTC), [
        {
            "Activo": names.get(position.instrumentID, f"Instrumento {position.instrumentID}"),
            "ID posición": str(position.positionID),
            "Lado": {True: "Largo", False: "Corto"}.get(getattr(position, "isBuy", None), "—"),
            "Unidades": position.units,
            "Importe (USD)": getattr(position, "amount", None),
            "P/G sin realizar (USD)": getattr(getattr(position, "unrealizedPnL", None), "pnL", None),
        }
        for position in portfolio.positions
    ]

page_header("Toshi · eToro Demo", section="Análisis y decisiones")

recent_decisions_sql = """
    SELECT logged_at AS "Evaluado (UTC)", ticker AS Activo, decision AS "Decisión",
           reason_code AS Motivo
    FROM decision_log WHERE mode = ? ORDER BY logged_at DESC, ticker LIMIT 50
"""

try:
    prepare_schema()
    with connect(read_only=True) as db:
        demo_positions = db.execute("""
            SELECT ticker AS Activo, qty AS Unidades, avg_entry_price AS Entrada,
                   opened_at AS "Apertura (UTC)", stop_price AS "Stop"
            FROM bot_positions WHERE mode = ? AND qty <> 0 ORDER BY ticker
        """, [demo_dispatch.MODE]).df()
        demo_state = db.execute(
            "SELECT state, halt_rule FROM bot_state WHERE mode = ?", [demo_dispatch.MODE],
        ).fetchone()
        demo_pending, demo_fills = db.execute("""
            SELECT COUNT(*) FILTER (WHERE status IN ('queued', 'claimed', 'acknowledged')),
                   COUNT(*) FILTER (WHERE status = 'filled')
            FROM orders WHERE mode = ?
        """, [demo_dispatch.MODE]).fetchone()
        demo_performance = db.execute("""
            SELECT snapshot_at, cash, equity, pnl_total, drawdown_pct
            FROM portfolio_snapshots WHERE mode = ?
            ORDER BY snapshot_at DESC LIMIT 1
        """, [demo_dispatch.MODE]).fetchone()
        demo_decisions = db.execute(recent_decisions_sql, [demo_dispatch.MODE]).df()
        demo_orders = db.execute("""
            SELECT updated_at AS "Actualizado (UTC)", ticker AS Activo,
                   CASE raw::JSON->'order'->>'action'
                       WHEN 'BUY' THEN 'Abrir largo'
                       WHEN 'SELL' THEN 'Abrir corto'
                       WHEN 'CLOSE' THEN 'Cerrar posición'
                       ELSE side
                   END AS "Operación",
                   CASE status
                       WHEN 'queued' THEN 'En cola'
                       WHEN 'claimed' THEN 'En conciliación'
                       WHEN 'acknowledged' THEN 'Recibida por eToro'
                       WHEN 'filled' THEN 'Confirmada por eToro'
                       WHEN 'cancelled' THEN 'Cancelada'
                       WHEN 'rejected' THEN 'Rechazada'
                       WHEN 'expired' THEN 'Caducada'
                       ELSE status
                   END AS Estado,
                   filled_qty AS Unidades, filled_avg_price AS "Precio ejecutado", reject_reason AS Motivo
            FROM orders WHERE mode = ? ORDER BY updated_at DESC LIMIT 50
        """, [demo_dispatch.MODE]).df()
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
    st.warning("Otra tarea está usando la base de datos. Recarga la página para volver a intentar.")
    st.stop()

labels = {"RUNNING": "Habilitado", "DISABLED": "Desactivado", "HALTED": "Parada de emergencia"}

demo_label = labels.get(demo_state[0], demo_state[0]) if demo_state else "Desactivado"
st.caption(f"Estado {demo_label} · Órdenes pendientes {demo_pending} · Ejecuciones confirmadas {demo_fills}")
if not demo_decisions.empty:
    demo_last = demo_decisions["Evaluado (UTC)"].iat[0]
    st.caption(f"Última evaluación · {demo_last:%Y-%m-%d %H:%M:%S} UTC")
if demo_performance:
    observed_at, demo_cash, demo_equity, demo_pnl, demo_drawdown = demo_performance
    cash_col, equity_col, pnl_col, drawdown_col = st.columns(4)
    cash_col.metric("Efectivo Demo", f"{demo_cash:,.2f} USD")
    equity_col.metric("Patrimonio Demo", f"{demo_equity:,.2f} USD")
    pnl_col.metric("Resultado acumulado", f"{demo_pnl:+,.2f} USD" if demo_pnl is not None else "—")
    drawdown_col.metric("Drawdown", f"{demo_drawdown:.2f} %" if demo_drawdown is not None else "—")
    st.caption(f"Última lectura de eToro · {observed_at:%Y-%m-%d %H:%M:%S} UTC")
else:
    st.caption("Aún no hay una lectura de cartera registrada.")
if demo_pending:
    st.info("Hay órdenes pendientes de confirmación. Consulta su estado en Órdenes Demo.")
risk_labels = {"daily_loss_limit": "límite de pérdida diaria", "drawdown_limit": "límite de drawdown"}
if demo_state and demo_state[1] in risk_labels:
    st.warning(f"Aperturas bloqueadas por {risk_labels[demo_state[1]]}.")
if st.button("Parada de emergencia Demo", disabled=demo_state is None or demo_state[0] == "HALTED"):
    try:
        demo_cycle.set_state("HALTED")
    except (AlmacenOcupado, TransactionException):
        st.warning("No se aplicó la parada Demo debido a otra escritura. Vuelve a pulsar el botón.")
    else:
        st.rerun()
positions_tab, demo_orders_tab, demo_decisions_tab, risk_tab = st.tabs(
    ["Posiciones abiertas", "Órdenes Demo", "Decisiones Demo", "Riesgo Demo"]
)
with positions_tab:
    if st.button("Consultar cartera de eToro Demo"):
        try:
            snapshot = read_demo_positions()
        except (demo_cycle.ConfigurationError, KeyError, ValueError):
            st.warning("El servicio web necesita la configuración de lectura Demo para consultar la cartera.")
        else:
            if snapshot is None:
                st.warning("eToro Demo no devolvió la cartera. Se conserva la última consulta de esta sesión.")
            else:
                st.session_state["toshi_demo_positions"] = snapshot
    snapshot = st.session_state.get("toshi_demo_positions")
    if snapshot is None:
        st.caption("Pulsa Consultar cartera para ver las posiciones de la cuenta Demo directamente desde eToro.")
    else:
        observed_at, broker_positions = snapshot
        st.caption(f"Cartera de eToro Demo consultada · {observed_at:%Y-%m-%d %H:%M:%S} UTC")
        if broker_positions:
            st.dataframe(broker_positions, hide_index=True)
        else:
            st.caption("eToro Demo devolvió cero posiciones abiertas.")

    st.markdown("**Diario local de Toshi**")
    if demo_positions.empty:
        st.caption("El diario local registra cero posiciones abiertas.")
    else:
        st.dataframe(demo_positions, hide_index=True)
with demo_decisions_tab:
    if demo_decisions.empty:
        st.caption("Aún no hay decisiones registradas en eToro Demo.")
    else:
        st.dataframe(demo_decisions, hide_index=True)
with demo_orders_tab:
    if demo_orders.empty:
        st.caption("Aún no hay órdenes registradas en eToro Demo.")
    else:
        st.dataframe(demo_orders, hide_index=True)

with risk_tab:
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
