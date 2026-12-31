"""Ciclo determinista de observación y ejecución simulada de Toshi."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

import pandas as pd

from ..core.ids import ulid
from ..core.timeutils import utcnow
from .storage import transaction

MODE = "toshi_simulated"
STRATEGY = "toshi_momentum_v1"
TICKERS = ("BTC-USD", "ETH-USD")
INITIAL_CASH = 1_000.0
NOTIONAL = 25.0
FEE_RATE = 0.001
STOP_LOSS = 0.03
TAKE_PROFIT = 0.05
MOMENTUM = 0.005
MAX_BAR_AGE = timedelta(minutes=5)
MAX_BAR_GAP = timedelta(minutes=10)
ORDER_TTL = timedelta(minutes=10)


def get_state(db) -> str:
    row = db.execute("SELECT state FROM bot_state WHERE mode = ?", [MODE]).fetchone()
    return row[0] if row else "DISABLED"


def set_state(state: str) -> None:
    if state not in {"RUNNING", "DISABLED", "HALTED"}:
        raise ValueError("Estado de Toshi inválido")
    now = utcnow()
    with transaction() as db:
        db.execute("""
            INSERT INTO bot_state (mode, state, updated_at) VALUES (?, ?, ?)
            ON CONFLICT (mode) DO UPDATE SET state = excluded.state, updated_at = excluded.updated_at
        """, [MODE, state, now])
        if state != "RUNNING":
            db.execute("""
                UPDATE orders SET status = 'cancelled', updated_at = ?, reject_reason = ?
                WHERE mode = ? AND status = 'queued'
            """, [now, state, MODE])


def cash_balance(db) -> float:
    change, = db.execute("""
        SELECT coalesce(sum(CASE WHEN side = 'buy' THEN -qty * price ELSE qty * price END
                            - commission), 0)
        FROM fills WHERE mode = ?
    """, [MODE]).fetchone()
    return INITIAL_CASH + change


def fresh_bars(quotes: pd.DataFrame, now: datetime, tickers=TICKERS) -> dict[str, tuple[datetime, float]]:
    required = {"ticker", "source", "price", "bar_closed_at"}
    if not required.issubset(quotes.columns):
        return {}
    bars = {}
    unique = quotes.drop_duplicates(subset="ticker", keep=False)
    for row in unique.itertuples(index=False):
        if str(row.ticker) not in tickers or str(row.source) != "yfinance":
            continue
        if not isinstance(row.bar_closed_at, datetime) or pd.isna(row.bar_closed_at):
            continue
        stamp = pd.Timestamp(row.bar_closed_at)
        if stamp.tzinfo is None or pd.isna(row.price):
            continue
        stamp = stamp.tz_convert(None)
        price = float(row.price)
        if timedelta(0) <= now - stamp <= MAX_BAR_AGE and 0 < price < math.inf:
            bars[row.ticker] = (stamp.to_pydatetime(), price)
    return bars


def decide(
    bar, prior, entry, *, check_protection: bool = True, short: bool = False, allow_short: bool = False,
) -> tuple[str, str]:
    if bar is None:
        return "HOLD", "no_fresh_bar"
    stamp, price = bar
    if prior and stamp <= prior[0]:
        return "HOLD", "bar_already_seen"
    if entry is not None and check_protection:
        direction = -1 if short else 1
        if direction * price <= direction * entry * (1 - direction * STOP_LOSS):
            return "CLOSE", "stop_loss"
        if direction * price >= direction * entry * (1 + direction * TAKE_PROFIT):
            return "CLOSE", "take_profit"
    if prior and timedelta(minutes=1) <= stamp - prior[0] <= MAX_BAR_GAP:
        change = price / prior[1] - 1
        if entry is not None:
            if short and change >= MOMENTUM:
                return "CLOSE", "positive_momentum"
            if not short and change <= -MOMENTUM:
                return "CLOSE", "negative_momentum"
        else:
            if change >= MOMENTUM:
                return "BUY", "positive_momentum"
            if allow_short and change <= -MOMENTUM:
                return "SELL", "negative_momentum"
    return "HOLD", "no_signal"


def _settle_order(db, bars, now) -> None:
    order = db.execute("""
        SELECT client_order_id, ticker, side, qty, notional, updated_at
        FROM orders WHERE mode = ? AND status = 'queued'
    """, [MODE]).fetchone()
    if order is None:
        return
    order_id, ticker, side, qty, notional, queued_at = order
    if now - queued_at > ORDER_TTL:
        db.execute("UPDATE orders SET status = 'expired', updated_at = ? WHERE client_order_id = ?",
                   [now, order_id])
        return
    bar = bars.get(ticker)
    if bar is None or bar[0] <= queued_at:
        return
    _, price = bar
    if side == "buy":
        qty = notional / price
        gross = notional
        if not math.isfinite(qty) or cash_balance(db) < gross * (1 + FEE_RATE):
            db.execute("""
                UPDATE orders SET status = 'rejected', updated_at = ?,
                    reject_reason = 'execution_limits' WHERE client_order_id = ?
            """, [now, order_id])
            return
        db.execute("""
            INSERT INTO bot_positions (ticker, mode, strategy_id, qty, avg_entry_price, opened_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, [ticker, MODE, STRATEGY, qty, price, now])
    else:
        gross = qty * price
        if not math.isfinite(gross):
            return
        db.execute("DELETE FROM bot_positions WHERE mode = ? AND ticker = ?", [MODE, ticker])
    db.execute("""
        UPDATE orders SET status = 'filled', filled_qty = ?, filled_avg_price = ?,
                          filled_at = ?, updated_at = ? WHERE client_order_id = ?
    """, [qty, price, now, now, order_id])
    db.execute("""
        INSERT INTO fills (fill_id, client_order_id, ticker, side, qty, price, filled_at,
                           commission, mode)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, [order_id, order_id, ticker, side, qty, price, now, gross * FEE_RATE, MODE])


def run_cycle(quotes: pd.DataFrame, *, now: datetime | None = None) -> str:
    """Evalúa un lote y deja una decisión por activo; los fills locales usan otra vela."""
    now = utcnow() if now is None else now
    bars = fresh_bars(quotes, now)
    with transaction() as db:
        state = get_state(db)
        if state != "RUNNING":
            return state
        # Dos ciclos, o un ciclo y un cambio de estado, compiten por esta fila.
        db.execute("UPDATE bot_state SET updated_at = ? WHERE mode = ?", [now, MODE])
        _settle_order(db, bars, now)
        position = db.execute("""
            SELECT ticker, qty, avg_entry_price FROM bot_positions WHERE mode = ?
        """, [MODE]).fetchone()
        pending = db.execute("""
            SELECT 1 FROM orders WHERE mode = ? AND status = 'queued'
        """, [MODE]).fetchone() is not None
        run_id = ulid()
        for ticker in TICKERS:
            bar = bars.get(ticker)
            prior = db.execute("SELECT closed_at, price FROM toshi_last_bar WHERE ticker = ?",
                               [ticker]).fetchone()
            own = position if position and position[0] == ticker else None
            action, reason = decide(bar, prior, own[2] if own else None)
            if action != "HOLD":
                if pending or (position and action == "BUY"):
                    action, reason = "HOLD", "exposure_limit"
                elif action == "BUY" and cash_balance(db) < NOTIONAL * (1 + FEE_RATE):
                    action, reason = "HOLD", "cash_limit"
                else:
                    side = "buy" if action == "BUY" else "sell"
                    identity = f"{MODE}:{STRATEGY}:{ticker}:{bar[0].isoformat()}:{side}"
                    order_id = str(uuid5(NAMESPACE_URL, identity))
                    queued = db.execute("""
                        INSERT INTO orders (client_order_id, run_id, mode, broker, ticker, side,
                                            order_type, qty, notional, status, updated_at)
                        VALUES (?, ?, ?, 'toshi-simulator', ?, ?, 'market', ?, ?, 'queued', ?)
                        ON CONFLICT DO NOTHING RETURNING client_order_id
                    """, [order_id, run_id, MODE, ticker, side, own[1] if own else None,
                          NOTIONAL if side == "buy" else None, now]).fetchone()
                    pending = queued is not None
                    if not pending:
                        action, reason = "HOLD", "duplicate_order"
            if bar and (prior is None or bar[0] > prior[0]):
                db.execute("""
                    INSERT INTO toshi_last_bar VALUES (?, ?, ?) ON CONFLICT (ticker)
                    DO UPDATE SET closed_at = excluded.closed_at, price = excluded.price
                """, [ticker, *bar])
            db.execute("""
                INSERT INTO decision_log
                    (decision_id, run_id, logged_at, mode, strategy_id, ticker, decision,
                     reason_code, context)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [f"{run_id}:{ticker}", run_id, now, MODE, STRATEGY, ticker, action, reason,
                  json.dumps({"bar_closed_at": bar[0].isoformat(), "price": bar[1]} if bar else {})])
    return "RUNNING"
