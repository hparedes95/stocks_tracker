"""Reproduce dos carteras hipotéticas a partir de una copia de DuckDB."""

import argparse
import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from itertools import groupby
from pathlib import Path

import duckdb

from .demo_dispatch import MODE
from .engine import MAX_BAR_AGE, MOMENTUM, STOP_LOSS, TAKE_PROFIT, TICKERS

MAX_SPREAD = 0.02
MAX_DIVERGENCE = 0.02


@dataclass(frozen=True)
class Trial:
    capital: float = 5000
    position_pct: float = 10
    trade_pct: float = 1
    daily_pct: float = 2
    drawdown_pct: float = 10
    reserve_usd: float = 0.01
    reserve_pct: float = 5
    broker_minimum: float = 10
    commission_bps: float = 0
    slippage_bps: float = 0

    @property
    def commission(self):
        return self.commission_bps / 10_000

    @property
    def slippage(self):
        return self.slippage_bps / 10_000

    def reserve(self, amount):
        return self.reserve_usd + amount * self.reserve_pct / 100


@dataclass(frozen=True)
class Position:
    opened_at: datetime
    price: float
    amount: float
    fee: float

    @property
    def units(self):
        return self.amount / self.price


@dataclass
class Account:
    trial: Trial
    require_cost_coverage: bool = False
    cash: float = field(init=False)
    peak: float = field(init=False)
    previous: float = field(init=False)
    day_start: float = field(init=False)
    day: object = None
    day_loss: float = 0
    halted: bool = False
    drawdown: float = 0
    positions: dict = field(default_factory=dict)
    marks: dict = field(default_factory=dict)
    closed: list = field(default_factory=list)
    snapshots: list = field(default_factory=list)
    candidates_below_cost: int = 0

    def __post_init__(self):
        self.cash = self.peak = self.previous = self.day_start = self.trial.capital

    def equity(self):
        return self.cash + sum(
            pos.units * self.marks[ticker] * (1 - self.trial.slippage) * (1 - self.trial.commission)
            for ticker, pos in self.positions.items()
        )

    def observe_risk(self, stamp):
        equity = self.equity()
        if self.day != stamp.date():
            self.day, self.day_start, self.day_loss = stamp.date(), self.previous, 0
        self.day_loss += max(0, self.previous - equity)
        self.previous = equity
        self.peak = max(self.peak, equity)
        drawdown = (self.peak - equity) / self.peak * 100
        self.drawdown = max(self.drawdown, drawdown)
        self.halted |= drawdown >= self.trial.drawdown_pct

    def size(self):
        if self.halted:
            return 0
        trial = self.trial
        equity = self.equity()
        basis = min(equity, trial.capital)
        committed = sum(pos.amount + trial.reserve(pos.amount) for pos in self.positions.values())
        gross = min(
            self.cash, basis - committed,
            basis * trial.position_pct / 100, basis * trial.trade_pct / 100,
            min(self.day_start, trial.capital) * trial.daily_pct / 100 - self.day_loss - committed,
            equity - self.peak * (1 - trial.drawdown_pct / 100) - committed,
        )
        reserve_room = (Decimal(str(gross)) - Decimal(str(trial.reserve_usd))) / (
            1 + Decimal(str(trial.reserve_pct)) / 100
        )
        cash_room = Decimal(str(self.cash)) / (1 + Decimal(str(trial.commission)))
        nominal = float(min(reserve_room, cash_room).quantize(Decimal("0.01"), rounding=ROUND_DOWN))
        return nominal if nominal >= trial.broker_minimum else 0

    def step(self, stamp, observations, rule):
        self.marks.update({ticker: context["bid"] for ticker, context in observations.items()})
        self.observe_risk(stamp)
        closing, buying = [], []
        for ticker, context in sorted(observations.items()):
            bid, ask = context["bid"], context["ask"]
            feature = context.get(rule) or {}
            change = feature.get("return_pct")
            pos = self.positions.get(ticker)
            bar_time = parse_time(context.get("bar_closed_at"))
            fresh = bar_time is not None and timedelta(0) <= stamp - bar_time < MAX_BAR_AGE
            if pos:
                if bid <= pos.price * (1 - STOP_LOSS):
                    closing.append((-3, ticker, "stop_loss"))
                elif bid >= pos.price * (1 + TAKE_PROFIT):
                    closing.append((-2, ticker, "take_profit"))
                elif fresh and change is not None and change <= -MOMENTUM * 100:
                    closing.append((-1, ticker, "negative_momentum"))
            elif fresh and change is not None and change >= MOMENTUM * 100:
                # Ambas carteras disponen de las dos referencias en las entradas.
                if (context.get("previous_bar") or {}).get("return_pct") is None or (
                    context.get("momentum_30m") or {}
                ).get("return_pct") is None:
                    continue
                spread = (ask - bid) / ask
                strength = change / 100 - spread
                if strength > 0 and (ask - bid) / bid <= MAX_SPREAD and (
                    abs(ask / context["price"] - 1) <= MAX_DIVERGENCE
                ):
                    if self.require_cost_coverage:
                        # Coste de abrir al ask y liquidar a bid, con gastos en ambos lados.
                        entry = ask * (1 + self.trial.slippage) * (1 + self.trial.commission)
                        exit_value = bid * (1 - self.trial.slippage) * (1 - self.trial.commission)
                        if change / 100 <= entry / exit_value - 1:
                            self.candidates_below_cost += 1
                            continue
                    buying.append((-strength, ticker))
        if closing:
            _, ticker, reason = min(closing)
            pos = self.positions.pop(ticker)
            price = self.marks[ticker] * (1 - self.trial.slippage)
            gross = pos.units * price
            fee = gross * self.trial.commission
            self.cash += gross - fee
            self.closed.append({
                "ticker": ticker, "opened_at": pos.opened_at, "closed_at": stamp,
                "entry_price": pos.price, "exit_price": price, "nominal_usd": pos.amount,
                "estimated_commission_usd": pos.fee + fee,
                "net_usd": gross - fee - pos.amount - pos.fee, "reason": reason,
            })
        elif buying:
            _, ticker = min(buying)
            amount = self.size()
            if amount:
                fee = amount * self.trial.commission
                price = observations[ticker]["ask"] * (1 + self.trial.slippage)
                self.cash -= amount + fee
                self.positions[ticker] = Position(stamp, price, amount, fee)
        self.observe_risk(stamp)
        self.snapshots.append({"at": stamp, "equity_usd": self.equity()})

    def report(self):
        result = {
            "closed_trades": len(self.closed), "realized_net_usd": sum(row["net_usd"] for row in self.closed),
            "ending_equity_usd": self.equity(), "max_observed_drawdown_pct": self.drawdown,
            "open_positions": sorted(self.positions), "trades": self.closed, "equity": self.snapshots,
        }
        if self.require_cost_coverage:
            result["candidates_below_cost"] = self.candidates_below_cost
        return result


def parse_time(value):
    if not value:
        return None
    stamp = datetime.fromisoformat(value)
    return stamp.astimezone(UTC).replace(tzinfo=None) if stamp.tzinfo else stamp


def valid_quote(context):
    bid, ask = context.get("bid"), context.get("ask")
    return all(isinstance(value, (int, float)) and math.isfinite(value) for value in (bid, ask)) and 0 < bid <= ask


def compare(conn, since, until, trial, *, cost_filter=False):
    rows = conn.execute("""
        SELECT logged_at, run_id, ticker, context
        FROM decision_log
        WHERE mode = ? AND ticker IN (?, ?) AND logged_at >= ? AND logged_at < ?
          AND (try_cast(context AS JSON)->'momentum_30m') IS NOT NULL
        ORDER BY logged_at, run_id, ticker, decision_id
    """, [MODE, *TICKERS, since, until]).fetchall()
    rules = {"current": "previous_bar", "momentum_30m": "momentum_30m"}
    accounts = {name: Account(trial) for name in rules}
    if cost_filter:
        for name, rule in tuple(rules.items()):
            filtered = f"{name}_cost_filter"
            rules[filtered] = rule
            accounts[filtered] = Account(trial, require_cost_coverage=True)
    cycles = usable = paired = 0
    for (stamp, _), group in groupby(rows, key=lambda row: row[:2]):
        cycles += 1
        observations = {ticker: json.loads(raw) for _, _, ticker, raw in group}
        observations = {ticker: context for ticker, context in observations.items() if valid_quote(context)}
        if not observations:
            continue
        usable += 1
        paired += sum((context.get("previous_bar") or {}).get("return_pct") is not None
                      and (context.get("momentum_30m") or {}).get("return_pct") is not None
                      for context in observations.values())
        for name, account in accounts.items():
            account.step(stamp, observations, rules[name])
    return {"since_utc": since, "until_utc_exclusive": until, "cycles": cycles, "cycles_with_quotes": usable,
            "observations_with_both_references": paired, "trial": vars(trial),
            "strategies": {name: account.report() for name, account in accounts.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="Copia existente de DuckDB")
    parser.add_argument("--since", required=True, help="Inicio ISO 8601, en UTC si se omite la zona")
    parser.add_argument("--until", required=True, help="Fin exclusivo ISO 8601")
    parser.add_argument("--commission-bps", type=float, required=True, help="Supuesto de comisión por lado")
    parser.add_argument("--slippage-bps", type=float, required=True, help="Supuesto de deslizamiento por lado")
    parser.add_argument("--cost-filter", action="store_true", help="Añade dos variantes con filtro de costes")
    args = parser.parse_args()
    since, until = parse_time(args.since), parse_time(args.until)
    if since >= until or not all(0 <= value < 10_000 for value in (args.commission_bps, args.slippage_bps)):
        parser.error("Revisa el intervalo y los supuestos de costes.")
    if not args.db.is_file():
        parser.error("La copia de DuckDB no existe.")
    trial = Trial(commission_bps=args.commission_bps, slippage_bps=args.slippage_bps)
    with duckdb.connect(str(args.db), read_only=True) as conn:
        result = compare(conn, since, until, trial, cost_filter=args.cost_filter)
    print(json.dumps(result, default=lambda stamp: stamp.isoformat(timespec="microseconds") + "Z",
                     ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
