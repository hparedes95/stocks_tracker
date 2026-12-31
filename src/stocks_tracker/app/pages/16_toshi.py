"""Panel de Toshi."""

import os
from datetime import UTC, datetime

import streamlit as st
from duckdb import TransactionException

from stocks_tracker.app.components.demo_horizon_panel import render_demo_horizon
from stocks_tracker.app.components.demo_risk_panel import render_demo_risk
from stocks_tracker.app.components.design import page_header
from stocks_tracker.app.runtime_reads import prepare_schema
from stocks_tracker.core.db import AlmacenOcupado, connect
from stocks_tracker.toshi import demo_cycle, demo_dispatch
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
           reason_code AS Motivo,
           round(try_cast(try_cast(context AS JSON)->'previous_bar'->>'return_pct' AS DOUBLE), 4)
               AS "Impulso original (%)",
           round(try_cast(try_cast(context AS JSON)->'momentum_30m'->>'return_pct' AS DOUBLE), 4)
               AS "Impulso 30 min (%)",
           try_cast(context AS JSON)->'momentum_30m'->>'signal' AS "Ensayo 30 min"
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
positions_tab, demo_orders_tab, demo_decisions_tab, risk_tab, horizon_tab = st.tabs(
    ["Posiciones abiertas", "Órdenes Demo", "Decisiones Demo", "Riesgo Demo", "Horizonte Demo"]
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
    render_demo_risk()

with horizon_tab:
    render_demo_horizon()
