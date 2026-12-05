"""Panel de Toshi."""

import streamlit as st
from duckdb import TransactionException

from stocks_tracker.app.components.design import page_header
from stocks_tracker.app.runtime_reads import prepare_schema
from stocks_tracker.core.db import AlmacenOcupado, connect
from stocks_tracker.toshi import demo_cycle, demo_dispatch
from stocks_tracker.toshi.engine import (
    FEE_RATE,
    INITIAL_CASH,
    MODE,
    NOTIONAL,
    STOP_LOSS,
    TAKE_PROFIT,
    cash_balance,
    get_state,
    set_state,
)

page_header("Toshi", section="Análisis y decisiones")

recent_decisions_sql = """
    SELECT logged_at AS "Evaluado (UTC)", ticker AS Activo, decision AS "Decisión",
           reason_code AS Motivo
    FROM decision_log WHERE mode = ? ORDER BY logged_at DESC, ticker LIMIT 50
"""

try:
    prepare_schema()
    with connect(read_only=True) as db:
        state = get_state(db)
        cash = cash_balance(db)
        positions = db.execute("""
            SELECT p.ticker AS Activo, p.qty AS Unidades, p.avg_entry_price AS Entrada,
                   b.price AS "Último precio", b.closed_at AS "Vela UTC"
            FROM bot_positions p LEFT JOIN toshi_last_bar b USING (ticker)
            WHERE p.mode = ?
        """, [MODE]).df()
        orders = db.execute("""
            SELECT updated_at AS "Actualizado (UTC)", ticker AS Activo, side AS Lado,
                   status AS Estado, filled_qty AS Unidades, filled_avg_price AS Precio
            FROM orders WHERE mode = ? ORDER BY updated_at DESC LIMIT 50
        """, [MODE]).df()
        decisions = db.execute(recent_decisions_sql, [MODE]).df()
        cycle_count, last_cycle = db.execute("""
            SELECT count(DISTINCT run_id), max(logged_at)
            FROM decision_log WHERE mode = ?
        """, [MODE]).fetchone()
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

with st.expander("eToro Demo", expanded=True):
    demo_label = labels[demo_state[0]] if demo_state else "Desactivado"
    st.caption(f"Estado {demo_label} · Órdenes pendientes {demo_pending} · Ejecuciones confirmadas {demo_fills}")
    if not demo_decisions.empty:
        demo_last = demo_decisions["Evaluado (UTC)"].iat[0]
        st.caption(f"Última evaluación · {demo_last:%Y-%m-%d %H:%M:%S} UTC")
    if demo_performance and demo_performance[3] is not None:
        observed_at, demo_cash, demo_equity, demo_pnl, demo_drawdown = demo_performance
        cash_col, equity_col, pnl_col, drawdown_col = st.columns(4)
        cash_col.metric("Efectivo Demo", f"{demo_cash:,.2f} USD")
        equity_col.metric("Patrimonio Demo", f"{demo_equity:,.2f} USD")
        pnl_col.metric("Resultado acumulado", f"{demo_pnl:+,.2f} USD")
        drawdown_col.metric("Drawdown", f"{demo_drawdown:.2f} %")
        st.caption(f"Última lectura de eToro · {observed_at:%Y-%m-%d %H:%M:%S} UTC")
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
    demo_decisions_tab, demo_orders_tab = st.tabs(["Decisiones Demo", "Órdenes Demo"])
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

st.info("Simulación local")
status, balance, performance = st.columns(3)
status.metric("Estado", labels[state])
balance.metric("Efectivo simulado", f"{cash:,.2f} USD")
equity = cash + (positions["Unidades"] * positions["Último precio"]).sum()
performance.metric("Rentabilidad simulada", f"{equity / INITIAL_CASH - 1:+.2%}")
if last_cycle is None:
    st.caption("Aún no hay ciclos registrados. El programador ejecuta los ciclos con la simulación habilitada.")
else:
    st.caption(f"Ciclos registrados · {cycle_count} · Último ciclo {last_cycle:%Y-%m-%d %H:%M:%S} UTC")
st.caption("Valoración al último precio observado, con comisiones simuladas ya contabilizadas.")
st.caption("La parada cancela órdenes simuladas pendientes y conserva las posiciones abiertas.")

c1, c2 = st.columns(2)
action = None
if state != "RUNNING":
    if c1.button("Rearmar simulación" if state == "HALTED" else "Activar simulación"):
        action = "RUNNING"
elif c1.button("Desactivar simulación"):
    action = "DISABLED"
if c2.button("Parada de emergencia", type="primary", disabled=state == "HALTED"):
    action = "HALTED"
if action is not None:
    try:
        set_state(action)
    except (AlmacenOcupado, TransactionException):
        st.warning("No se aplicó el cambio debido a otra escritura. Vuelve a pulsar el botón.")
    else:
        st.rerun()

st.caption(
    f"Impulso BTC/ETH en largo · Una posición de hasta {NOTIONAL:g} USD · "
    f"Stop {STOP_LOSS:.0%} · Objetivo {TAKE_PROFIT:.0%} · Comisión simulada {FEE_RATE:.1%} por lado"
)
open_tab, orders_tab, decisions_tab = st.tabs(["Posiciones abiertas", "Órdenes", "Decisiones"])
with open_tab:
    st.dataframe(positions, hide_index=True)
with orders_tab:
    st.dataframe(orders, hide_index=True)
with decisions_tab:
    st.dataframe(decisions, hide_index=True)
