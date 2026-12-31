"""Política de riesgo editable de eToro Demo, acotada por la política del operador."""

from typing import Annotated

from pydantic import BaseModel, Field

from ..core.timeutils import utcnow
from .demo_dispatch import MODE
from .storage import transaction

PERCENTAGES = (
    "max_risk_per_trade_pct", "max_position_pct", "max_daily_loss_pct", "max_drawdown_pct",
)
Percent = Annotated[float, Field(gt=0, le=100, allow_inf_nan=False)]


class Limits(BaseModel):
    capital_usd: Annotated[float, Field(gt=0, le=1e12, allow_inf_nan=False)] | None = None
    max_risk_per_trade_pct: Percent
    max_position_pct: Percent
    max_daily_loss_pct: Percent
    max_drawdown_pct: Percent


def latest(conn, binding):
    return conn.execute("""
        SELECT revision, limits FROM toshi_demo_risk_history
        WHERE binding = ? ORDER BY revision DESC LIMIT 1
    """, [binding]).fetchone()


def read(conn):
    return conn.execute("""
        SELECT r.binding, r.ceiling, r.applied_revision, r.anchor_equity,
               r.allocated_equity, r.committed_usd, r.available_usd, r.observed_at
        FROM toshi_demo_risk_runtime r JOIN bot_state b ON b.rearm_note = r.binding
        WHERE b.mode = ?
    """, [MODE]).fetchone()


def limits_for_cycle(conn, policy, portfolio, now):
    """Publica la revisión efectivamente evaluada y calcula su capacidad de entrada."""
    binding = policy.journal_binding
    ceiling = Limits(capital_usd=policy.experimental_capital_usd,
                     **{name: getattr(policy, name) for name in PERCENTAGES})
    current = latest(conn, binding)
    if current is None or policy.capital_basis != "demo_equity":
        conn.execute("""
            INSERT INTO toshi_demo_risk_runtime (binding, ceiling, applied_revision)
            VALUES (?, ?, 0) ON CONFLICT (binding) DO UPDATE SET ceiling = excluded.ceiling
        """, [binding, ceiling.model_dump_json()])
        return 0, float("inf"), None

    revision, raw = current
    limits = Limits.model_validate_json(raw)
    capital = limits.capital_usd
    broker_equity = portfolio.equity
    if capital is None or broker_equity is None:
        return revision, 0.0, "assigned_equity_unavailable"
    previous = conn.execute("""
        SELECT anchor_equity, anchor_at FROM toshi_demo_risk_runtime WHERE binding = ?
    """, [binding]).fetchone()
    anchor, anchor_at = previous if previous and previous[0] is not None else (broker_equity, now)
    peak, = conn.execute("""
        SELECT max(equity) FROM portfolio_snapshots WHERE mode = ? AND snapshot_at >= ? AND snapshot_at <= ?
    """, [MODE, anchor_at, now]).fetchone()
    # Las ganancias mejoran el resultado, pero el capital utilizable nunca supera el tope.
    project_equity = capital + broker_equity - anchor
    equity = min(capital, project_equity)
    peak_equity = capital + max(anchor, broker_equity, peak or anchor) - anchor
    committed = sum(position.amount * (getattr(position, "leverage", None) or 1)
                    + policy.order_cost_reserve(position.amount * (getattr(position, "leverage", None) or 1))
                    for position in portfolio.positions)
    available = max(0.0, min(equity - committed, portfolio.credit))
    baseline, = conn.execute("SELECT day_start_equity FROM bot_state WHERE mode = ?", [MODE]).fetchone()
    day_start = max(anchor_at, now.replace(hour=0, minute=0, second=0, microsecond=0))
    day_baseline = anchor if anchor_at == day_start or baseline is None else baseline
    losses, = conn.execute("""
        WITH moves AS (
            SELECT equity, lag(equity, 1, ?) OVER (ORDER BY snapshot_at) AS previous
            FROM portfolio_snapshots WHERE mode = ? AND snapshot_at >= ? AND snapshot_at <= ?
        )
        SELECT coalesce(sum(greatest(previous - equity, 0)), 0) FROM moves
    """, [day_baseline, MODE, day_start, now]).fetchone()
    position, risk, daily, drawdown = (
        min(getattr(limits, name), getattr(ceiling, name)) / 100
        for name in ("max_position_pct", "max_risk_per_trade_pct", "max_daily_loss_pct", "max_drawdown_pct")
    )
    initial_day_equity = max(0.0, min(capital, capital + day_baseline - anchor))
    room, reason = min(
        (available, "assigned_capital_limit"),
        (equity * position, "assigned_position_limit"),
        (equity * risk, "assigned_trade_risk_limit"),
        (initial_day_equity * daily - losses - committed, "assigned_daily_loss_limit"),
        (project_equity - peak_equity * (1 - drawdown) - committed, "assigned_drawdown_limit"),
    )
    conn.execute("""
        INSERT INTO toshi_demo_risk_runtime VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (binding) DO UPDATE SET ceiling = excluded.ceiling,
            applied_revision = excluded.applied_revision, anchor_equity = excluded.anchor_equity,
            anchor_at = excluded.anchor_at, allocated_equity = excluded.allocated_equity,
            committed_usd = excluded.committed_usd, available_usd = excluded.available_usd,
            observed_at = excluded.observed_at
    """, [binding, ceiling.model_dump_json(), revision, anchor, anchor_at, project_equity,
          committed, available, now])
    return revision, max(0.0, room), reason


def save(limits: Limits, expected_revision: int, expected_binding: str) -> int:
    with transaction() as conn:
        runtime = read(conn)
        if runtime is None or runtime[0] != expected_binding:
            raise ValueError("La cuenta Demo activa ha cambiado. Recarga el panel.")
        binding, ceiling_raw, *_ = runtime
        ceiling = Limits.model_validate_json(ceiling_raw)
        if ceiling.capital_usd is not None:
            raise ValueError("La edición requiere la política dinámica de eToro Demo.")
        if any(getattr(limits, name) > getattr(ceiling, name) for name in PERCENTAGES):
            raise ValueError("Los porcentajes no pueden superar los máximos del operador.")
        previous = latest(conn, binding)
        if (previous[0] if previous else 0) != expected_revision:
            raise ValueError("Ya hay una revisión más reciente. Recarga el panel.")
        if limits.capital_usd is None:
            raise ValueError("Indica el capital asignado.")
        conn.execute("""
            UPDATE bot_state SET updated_at = ? WHERE mode = ? AND rearm_note = ?
        """, [utcnow(), MODE, binding])
        if conn.execute("""
            SELECT 1 FROM orders WHERE mode = ? AND status = 'claimed' LIMIT 1
        """, [MODE]).fetchone():
            raise ValueError("Hay un envío en curso o sin confirmar. Espera a que se concilie.")
        revision = expected_revision + 1
        conn.execute("INSERT INTO toshi_demo_risk_history VALUES (?, ?, ?, ?)",
                     [binding, revision, utcnow(), limits.model_dump_json()])
        conn.execute("""
            UPDATE orders SET status = 'cancelled', updated_at = ?, reject_reason = 'risk_policy_changed'
            WHERE mode = ? AND status = 'queued'
              AND (raw::JSON->'order'->>'action') IN ('BUY', 'SELL')
        """, [utcnow(), MODE])
        return revision
