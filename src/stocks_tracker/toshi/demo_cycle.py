"""Ciclo autónomo de Stocks Tracker para una cuenta dedicada eToro Demo."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from time import monotonic, sleep
from typing import Annotated, Literal, NamedTuple
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from ..core import db
from ..core.ids import ulid
from ..core.observability import emit
from ..core.timeutils import utcnow
from ..core.trading_calendar import session_status
from ..providers.base import ProviderError
from ..providers.yfinance_provider import YFinanceProvider
from . import demo_risk
from .demo_dispatch import (
    MODE,
    Buy,
    Close,
    Leverage,
    OpenClawDemo,
    OpenOrder,
    PositiveID,
    PositiveNumber,
    Sell,
    dispatch,
    enqueue,
    persist_acknowledgement,
)
from .demo_equities import (
    MARKET,
    WATCH_COUNT,
    daily_stock_signal,
    ranked_equities,
    short_term_stock_ranking,
)
from .demo_market import EtoroDemoMarket, Portfolio, Quote
from .engine import MAX_BAR_AGE, STOP_LOSS, TAKE_PROFIT, TICKERS, decide, fresh_bars
from .momentum_observation import evidence as momentum_evidence
from .storage import transaction

MAX_SPREAD = 0.02
MAX_PRICE_DIVERGENCE = 0.02
ORDER_LIFETIME = timedelta(seconds=30)
QUOTE_RETRY_SECONDS = 10
MAX_QUOTE_ATTEMPTS = 6
# Reserva parte del tiempo de la unidad systemd para evaluar y despachar.
QUOTE_RETRY_CUTOFF_SECONDS = 65
STRATEGY = "toshi_demo_momentum_after_spread_v2"
CENT = Decimal("0.01")


class ConfigurationError(ValueError):
    """Error de configuración apto para informar sin revelar su contenido."""


class TradeOption(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["BUY", "SELL"]
    settlement: Literal["real", "cfd"]
    leverage: Leverage
    minimum_margin_usd: PositiveNumber
    minimum_exposure_usd: PositiveNumber
    stop_loss_pct: Annotated[float, Field(gt=0, lt=100, strict=True)]
    take_profit_pct: Annotated[float, Field(gt=0, lt=100, strict=True)]
    roundtrip_cost_pct: Annotated[float, Field(ge=0, lt=100, strict=True)]
    roundtrip_cost_usd: Annotated[float, Field(ge=0, allow_inf_nan=False, strict=True)]

    @model_validator(mode="after")
    def check_product(self) -> TradeOption:
        if self.settlement == "real" and (self.action != "BUY" or self.leverage != 1):
            raise ValueError("El producto al contado solo admite compras a x1")
        return self


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account_id: PositiveID
    customer_id: PositiveID
    instruments: dict[str, Annotated[int, Field(gt=0, le=2**31 - 1, strict=True)]]
    trade_options: dict[str, list[TradeOption]] = Field(default_factory=dict)
    stock_rank_by_momentum: bool = False
    order_usd: PositiveNumber | None = None
    min_order_usd: PositiveNumber | None = None
    cost_reserve_usd: PositiveNumber
    cost_reserve_pct: Annotated[float, Field(ge=0, lt=100, strict=True, allow_inf_nan=False)] = 0.0
    daily_budget_usd: PositiveNumber | None = None
    total_budget_usd: PositiveNumber | None = None
    capital_basis: Literal["fixed", "demo_equity"] = "fixed"
    experimental_capital_usd: PositiveNumber | None = Field(default=None, validate_default=True)
    max_position_pct: Annotated[float, Field(gt=0, le=100, strict=True, allow_inf_nan=False)]
    max_risk_per_trade_pct: Annotated[float, Field(gt=0, le=100, strict=True, allow_inf_nan=False)]
    max_daily_loss_pct: Annotated[float, Field(gt=0, lt=100, strict=True, allow_inf_nan=False)]
    max_drawdown_pct: Annotated[float, Field(gt=0, lt=100, strict=True, allow_inf_nan=False)]
    stop_file: Path

    @field_validator("experimental_capital_usd")
    @classmethod
    def require_fixed_capital(cls, capital: float | None, info: ValidationInfo) -> float | None:
        if info.data.get("capital_basis") == "fixed" and capital is None:
            raise ValueError("Se requiere el capital aprobado para la base fija")
        return capital

    @model_validator(mode="after")
    def check_limits(self) -> Policy:
        if not set(TICKERS) <= self.instruments.keys() or len(set(self.instruments.values())) != len(self.instruments):
            raise ValueError("Se requiere un ID Demo único por activo, con BTC y ETH")
        if self.trade_options and (self.order_usd is not None or not self.trade_options.keys() <= self.instruments.keys()):
            raise ValueError("Las opciones Demo requieren activos configurados y nominal dinámico")
        for options in self.trade_options.values():
            if not options or len({(o.action, o.settlement, o.leverage) for o in options}) != len(options):
                raise ValueError("Cada opción Demo debe ser única por sentido, liquidación y multiplicador")
        for ticker in self.instruments.keys() - set(TICKERS):
            options = self.trade_options.get(ticker, ())
            if len(options) != 1 or (options[0].action, options[0].settlement, options[0].leverage) != ("BUY", "real", 1):
                raise ValueError("Acciones y ETF requieren un producto verificado al contado a x1")
        if self.order_usd is None and self.min_order_usd is None:
            raise ValueError("El nominal dinámico requiere el mínimo verificado del bróker")
        if self.order_usd is not None and self.min_order_usd is not None and self.order_usd < self.min_order_usd:
            raise ValueError("El nominal fijo queda por debajo del mínimo del bróker")
        budgets = [amount for amount in (self.daily_budget_usd, self.total_budget_usd) if amount is not None]
        if any(self.reserve > amount for amount in budgets):
            raise ValueError("El nominal y la reserva deben caber dentro de los presupuestos")
        if len(budgets) == 2 and budgets[0] > budgets[1]:
            raise ValueError("El presupuesto bruto diario no puede superar al total")
        if not self.stop_file.is_absolute() or not self.stop_file.parent.is_dir():
            raise ValueError("STOP debe apuntar a un directorio existente del operador")
        if self.capital_basis == "fixed":
            if self.gateway_cap_usd < self.minimum_nominal:
                raise ValueError("El importe mínimo y su reserva exceden la política de riesgo")
        elif self.experimental_capital_usd is not None or self.order_usd is not None:
            raise ValueError("La base de saldo Demo usa el patrimonio del bróker y un nominal dinámico")
        return self

    @property
    def journal_binding(self) -> str:
        if self.capital_basis == "demo_equity":
            return f"etoro_demo:{self.account_id}:{self.customer_id}:capital=demo_equity"
        return f"etoro_demo:{self.account_id}:{self.customer_id}:capital={self.experimental_capital_usd}"

    @property
    def gateway_products(self) -> dict[str, dict[str, dict[str, list[int]]]]:
        products = {}
        for ticker, options in self.trade_options.items():
            choices = {}
            for option in sorted(options, key=lambda value: value.leverage):
                choices.setdefault(option.action, {}).setdefault(option.settlement, []).append(option.leverage)
            products[str(self.instruments[ticker])] = choices
        return products

    @property
    def stopped(self) -> bool:
        try:
            self.stop_file.lstat()
        except FileNotFoundError:
            return not self.stop_file.parent.is_dir()
        except OSError:
            return True
        return True

    @property
    def reserve(self) -> float:
        return self.minimum_nominal + self.order_cost_reserve(self.minimum_nominal)

    def order_cost_reserve(self, nominal: float) -> float:
        return self.cost_reserve_usd + nominal * self.cost_reserve_pct / 100

    def nominal_from_limit(self, gross: float) -> float:
        available = Decimal(str(gross)) - Decimal(str(self.cost_reserve_usd))
        factor = 1 + Decimal(str(self.cost_reserve_pct)) / 100
        return float((available / factor).quantize(CENT, rounding=ROUND_DOWN))

    @property
    def minimum_nominal(self) -> float:
        return self.order_usd if self.order_usd is not None else self.min_order_usd

    def position_cap(self, broker_equity: float) -> float:
        capital = (broker_equity if self.experimental_capital_usd is None
                   else min(self.experimental_capital_usd, broker_equity))
        return capital * self.max_position_pct / 100

    def trade_risk_cap(self, broker_equity: float) -> float:
        # Se presupuesta la exposición íntegra, incluidos costes y apalancamiento.
        capital = broker_equity if self.experimental_capital_usd is None else self.experimental_capital_usd
        return capital * self.max_risk_per_trade_pct / 100

    @property
    def gateway_cap_usd(self) -> float | None:
        if self.capital_basis == "demo_equity":
            return None
        if self.order_usd is not None:
            return self.order_usd
        gross = min(self.position_cap(self.experimental_capital_usd),
                    self.trade_risk_cap(self.experimental_capital_usd),
                    self.experimental_capital_usd * self.max_daily_loss_pct / 100)
        return self.nominal_from_limit(gross)


def set_state(state: str, *, policy: Policy | None = None) -> None:
    if state not in {"RUNNING", "DISABLED", "HALTED"} or (state == "RUNNING" and policy is None):
        raise ValueError("Estado o política Demo inválidos")
    now = utcnow()
    with transaction() as conn:
        prior = conn.execute("SELECT rearm_note FROM bot_state WHERE mode = ?", [MODE]).fetchone()
        binding = prior[0] if prior else None
        if policy is not None and binding not in (None, policy.journal_binding):
            raise ValueError("La cuenta o el capital aprobado difieren del diario Demo")
        conn.execute("""
            INSERT INTO bot_state (mode, state, rearm_note, updated_at) VALUES (?, ?, ?, ?)
            ON CONFLICT (mode) DO UPDATE SET state = excluded.state,
                rearm_note = excluded.rearm_note, updated_at = excluded.updated_at
        """, [MODE, state, policy.journal_binding if policy is not None else binding, now])
        if state != "RUNNING":
            conn.execute("""
                UPDATE orders SET status = 'cancelled', updated_at = ?, reject_reason = ?
                WHERE mode = ? AND status = 'queued'
            """, [now, state, MODE])


class OwnedPosition(NamedTuple):
    ticker: str
    instrument: int
    position_id: int
    units: float
    entry: float
    short: bool
    leverage: int | None
    stop_loss: float | None
    take_profit: float | None
    broker_order_id: str | None
    filled_at: datetime | None


def _owned(conn) -> list[OwnedPosition]:
    rows = conn.execute("""
        SELECT ticker, (raw::JSON->'order'->>'instrument_id')::BIGINT,
               (raw::JSON->'verified_fill'->>'position_id')::BIGINT, filled_qty, filled_avg_price,
               coalesce(raw::JSON->'order'->>'action', 'BUY') = 'SELL', (raw::JSON->'order'->>'leverage')::INTEGER,
               (raw::JSON->'order'->>'stop_loss')::DOUBLE, (raw::JSON->'order'->>'take_profit')::DOUBLE,
               broker_order_id, filled_at
        FROM orders b WHERE b.mode = ? AND b.status = 'filled'
          AND coalesce(b.raw::JSON->'order'->>'action', CASE WHEN b.side = 'buy' THEN 'BUY' END) IN ('BUY', 'SELL')
          AND NOT EXISTS (
              SELECT 1 FROM orders c WHERE c.mode = b.mode
                AND coalesce(c.raw::JSON->'order'->>'action', CASE WHEN c.side = 'sell' THEN 'CLOSE' END) = 'CLOSE'
                AND c.status = 'filled'
                AND (c.raw::JSON->'verified_fill'->>'position_id') =
                    (b.raw::JSON->'verified_fill'->>'position_id')
          )
    """, [MODE]).fetchall()
    return [OwnedPosition(*row) for row in rows]


class DemoCycle:
    def __init__(self, policy: Policy, gateway: OpenClawDemo, broker: EtoroDemoMarket,
                 *, binding: str, provider=None):
        self.policy = policy
        self.gateway = gateway
        self.broker = broker
        self.binding = binding
        self.provider = provider if provider is not None else YFinanceProvider()
        self.ids = set(policy.instruments.values())

    def _gateway_problem(self, *, require_write: bool) -> str | None:
        account_mode = self.policy.capital_basis == "demo_equity"
        return self.gateway.readiness_problem(
            self.binding, self.ids, self.policy.gateway_cap_usd, require_write=require_write,
            account_risk_pct=self.policy.max_risk_per_trade_pct if account_mode else None,
            cost_reserve_usd=self.policy.cost_reserve_usd if account_mode else None,
            cost_reserve_pct=self.policy.cost_reserve_pct if account_mode else None,
            products=self.policy.gateway_products,
        )

    def _quote_problems(self, market: dict[int, Quote], now: datetime, tickers=TICKERS) -> dict[str, str]:
        problems = {}
        for ticker in tickers:
            instrument = self.policy.instruments[ticker]
            quote = market.get(instrument)
            problem = quote.problem(now) if quote is not None else "sin cotización verificable"
            if problem is not None:
                problems[ticker] = problem
        return problems

    def preflight_problem(self, *, require_write: bool = False) -> str | None:
        """Comprueba conexiones Demo con consultas de lectura."""
        gateway_problem = self._gateway_problem(require_write=require_write)
        if gateway_problem is not None:
            return gateway_problem
        portfolio = self.broker.portfolio()
        if portfolio is None:
            return "eToro Demo no devolvió una cartera verificable"
        equity = portfolio.equity
        if equity is None or equity <= 0:
            return "eToro Demo no devolvió un patrimonio utilizable para los límites de pérdida"
        if self.policy.reserve > self.policy.position_cap(equity):
            return "la orden y su reserva superan el límite por posición"
        if self.policy.reserve > self.policy.trade_risk_cap(equity):
            return "la orden y su reserva superan el riesgo por operación"
        market = self.broker.quotes({self.policy.instruments[ticker] for ticker in TICKERS})
        problems = self._quote_problems(market, utcnow())
        if problems:
            detail = ", ".join(f"{ticker} ({reason})" for ticker, reason in problems.items())
            return f"eToro Demo no devolvió cotizaciones utilizables para {detail}"
        return None

    def run(self) -> str:
        started = monotonic()
        with db.connect(read_only=True) as conn:
            state = conn.execute("SELECT state, rearm_note FROM bot_state WHERE mode = ?", [MODE]).fetchone()
            outstanding = conn.execute("""
                SELECT client_order_id, broker_order_id FROM orders WHERE mode = ?
                  AND status IN ('claimed', 'acknowledged')
            """, [MODE]).fetchall()
            owned = _owned(conn) if state and state[1] and not outstanding else []

        if state is None or state[1] is None:
            return "disabled"
        if state[1] != self.policy.journal_binding:
            return "risk_binding_changed"
        if outstanding:
            reconciled = []
            for client_id, broker_id in outstanding:
                reference = UUID(client_id)
                if broker_id is None and isinstance(self.gateway, OpenClawDemo):
                    receipt = self.gateway.receipt(reference, self.binding)
                    if receipt is not None:
                        persist_acknowledgement(receipt)
                reconciled.append(self.broker.reconcile(reference))
            return "reconciled" if all(reconciled) else "awaiting_reconciliation"
        if state[0] != "RUNNING" or self.policy.stopped:
            return "stopped"
        if self._gateway_problem(require_write=True) is not None:
            return "gateway_unavailable"

        portfolio = self.broker.portfolio()
        if portfolio is None:
            emit("toshi.demo_broker_data_unavailable", level="warning", reason="portfolio")
            return "broker_data_unavailable"
        if not portfolio.busy and self._reconcile_broker_closes(owned, portfolio, utcnow()):
            return "reconciled"

        ranks = {}
        watched = list(TICKERS)
        equities = self.policy.instruments.keys() - set(TICKERS)
        if equities and session_status(MARKET, utcnow())[0]:
            ranking_time = utcnow()
            with db.connect(read_only=True) as conn:
                ranking = (
                    short_term_stock_ranking(conn, ranking_time) if self.policy.stock_rank_by_momentum
                    else ranked_equities(conn, ranking_time, stocks_only=True)
                )
            held = {position.ticker for position in owned} & equities
            ranks = {ticker: score for ticker, score in ranking.items() if ticker in equities}
            watched.extend(dict.fromkeys([*sorted(held), *list(ranks)[:WATCH_COUNT]]))
        ids = {self.policy.instruments[ticker] for ticker in watched}
        try:
            quotes = self.provider.fetch_quotes(list(TICKERS), closed_only=True)
        except ProviderError:
            return "signal_feed_unavailable"

        attempts = []
        for attempt in range(MAX_QUOTE_ATTEMPTS):
            if attempt:
                if monotonic() - started + QUOTE_RETRY_SECONDS >= QUOTE_RETRY_CUTOFF_SECONDS:
                    break
                sleep(QUOTE_RETRY_SECONDS)
                if self.policy.stopped:
                    return "stopped"
            market = self.broker.quotes(ids)
            now = utcnow()
            problems = self._quote_problems(market, now, watched)
            usable = len(problems) < len(watched)
            if attempt and usable:
                portfolio = self.broker.portfolio()
                if portfolio is None:
                    emit("toshi.demo_broker_data_unavailable", level="warning", reason="portfolio")
                    return "broker_data_unavailable"
                now = utcnow()
                problems = self._quote_problems(market, now, watched)
                usable = len(problems) < len(watched)
            attempts.append({"checked_at": now, "problems": problems})
            if usable:
                break
        if not usable:
            emit("toshi.demo_broker_data_unavailable", level="warning", reason="quotes",
                 initial_quotes=attempts[0]["problems"], retry_quotes=problems, quote_attempts=attempts)
            return "broker_data_unavailable"
        if len(attempts) > 1:
            emit("toshi.demo_quotes_recovered", initial_quotes=attempts[0]["problems"], quote_attempts=attempts)

        for ticker in problems:
            market.pop(self.policy.instruments[ticker], None)
        candidate = self._evaluate(quotes, portfolio, market, now, watched=watched, ranks=ranks)
        if isinstance(candidate, str):
            return candidate
        ticker, stamp, order, risk_revision = candidate
        intent = f"{STRATEGY}:{ticker}:{stamp.isoformat()}:{order.action}"
        if ticker not in TICKERS and isinstance(order, OpenOrder):
            intent = f"{STRATEGY}:daily:{ticker}:{ranks[ticker][1].isoformat()}:BUY"
        reference = enqueue(intent, order,
                            expires_at=min(now + ORDER_LIFETIME, stamp + MAX_BAR_AGE), ticker=ticker,
                            cost_reserve_usd=self.policy.order_cost_reserve(order.usd * (order.leverage or 1))
                            if isinstance(order, OpenOrder) else None,
                            risk_revision=risk_revision if isinstance(order, OpenOrder) and risk_revision else None)
        return dispatch(reference, self.gateway, stop_file=self.policy.stop_file)

    def _reconcile_broker_closes(self, owned, portfolio, now):
        observed = {position.positionID for position in portfolio.positions}
        missing = [position for position in owned if position.position_id not in observed
                   and position.filled_at is not None and position.broker_order_id is not None]
        if not missing:
            return False
        oldest = min(position.filled_at.date() for position in missing)
        history = self.broker.closed_trades(max(oldest, now.date() - timedelta(days=364)))
        matched = []
        for position in missing:
            rows = [trade for trade in history if trade.positionId == position.position_id]
            if len(rows) != 1:
                continue
            trade, = rows
            closed = trade.closeTimestamp.astimezone(UTC).replace(tzinfo=None)
            if (str(trade.orderId) == position.broker_order_id and trade.instrumentId == position.instrument
                    and trade.isBuy != position.short and trade.units == position.units
                    and trade.openRate == position.entry and position.filled_at <= closed <= now):
                matched.append((position, trade, closed))
        if not matched:
            return False
        saved = False
        with transaction() as conn:
            remaining = set(_owned(conn))
            for position, trade, closed in matched:
                if position not in remaining:
                    continue
                intent = f"broker_history_close:{position.position_id}"
                reference = str(uuid5(NAMESPACE_URL, f"{MODE}:{intent}"))
                side = "buy" if position.short else "sell"
                close_order = Close(instrument_id=position.instrument, position_id=position.position_id,
                                    units=position.units, position_side="short" if position.short else None)
                record = json.dumps({"order": close_order.model_dump(exclude_none=True),
                                     "verified_fill": {"position_id": position.position_id},
                                     "broker_trade_history": trade.model_dump(mode="json")})
                order = conn.execute("""
                    INSERT INTO orders (client_order_id, intent_id, mode, broker, ticker, side, order_type,
                                       status, filled_qty, filled_avg_price, filled_at, updated_at, raw)
                    VALUES (?, ?, ?, 'etoro', ?, ?, 'broker_history', 'filled', ?, ?, ?, ?, ?)
                    ON CONFLICT DO NOTHING RETURNING client_order_id
                """, [reference, intent, MODE, position.ticker, side, trade.units, trade.closeRate,
                      closed, now, record]).fetchone()
                if order:
                    conn.execute("""
                        INSERT INTO fills (fill_id, client_order_id, ticker, side, qty, price, filled_at, commission, mode)
                        VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)
                    """, [reference, reference, position.ticker, side, trade.units, trade.closeRate, closed, MODE])
                    saved = True
        return saved

    def _entry_order(self, ticker, action, exposure, signal, strength, entry_price):
        instrument = self.policy.instruments[ticker]
        options = self.policy.trade_options.get(ticker)
        if options is None:
            return Buy(instrument_id=instrument, usd=exposure,
                       stop_loss=entry_price * (1 - STOP_LOSS),
                       take_profit=entry_price * (1 + TAKE_PROFIT)), strength * exposure

        candidates = []
        for option in options:
            if option.action != action:
                continue
            stop_pct = option.stop_loss_pct / 100
            budget = exposure * min(1.0, STOP_LOSS / stop_pct)
            margin = float((Decimal(str(budget)) / option.leverage).quantize(CENT, rounding=ROUND_DOWN))
            value = margin * option.leverage
            if margin < option.minimum_margin_usd or value < max(self.policy.minimum_nominal,
                                                                 option.minimum_exposure_usd):
                continue
            cost = option.roundtrip_cost_usd + option.roundtrip_cost_pct / 100 * value
            net = strength * value - cost
            reserve = self.policy.order_cost_reserve(value)
            if net <= 0 or cost + (signal - strength) * value > reserve:
                continue
            limit = min(signal * value, reserve)
            direction = 1 if action == "BUY" else -1
            order_type = Buy if action == "BUY" else Sell
            order = order_type(
                instrument_id=instrument, usd=margin, leverage=option.leverage, settlement=option.settlement,
                cost_limit_usd=limit, stop_loss=entry_price * (1 - direction * stop_pct),
                take_profit=entry_price * (1 + direction * option.take_profit_pct / 100),
            )
            candidates.append((order, net))
        return max(candidates, key=lambda candidate: (candidate[1], -candidate[0].leverage), default=None)

    def _evaluate(self, quotes, portfolio: Portfolio, market, now, *, watched=TICKERS, ranks=None):
        bars = fresh_bars(quotes, now, watched)
        ranks = ranks or {}
        has_equities = any(ticker not in TICKERS for ticker in watched)
        equities_open = has_equities and session_status(MARKET, now)[0]
        entry_window = equities_open and session_status(MARKET, now + ORDER_LIFETIME)[0]
        with transaction() as conn:
            # Una orden en cola que no llegó a reclamarse se vuelve a evaluar
            # desde otra vela. Los envíos reclamados se concilian en run().
            conn.execute("""
                UPDATE orders SET status = 'cancelled', updated_at = ?,
                    reject_reason = 'cycle_interrupted'
                WHERE mode = ? AND status = 'queued'
            """, [now, MODE])
            positions = _owned(conn)
            if portfolio.busy:
                return "broker_pending_orders"
            expected = {(row.position_id, row.instrument, row.units) for row in positions}
            observed = {(pos.positionID, pos.instrumentID, pos.units) for pos in portfolio.positions}
            owned_by_ticker = {row.ticker: row for row in positions}
            if (len(owned_by_ticker) != len(positions)
                    or len(portfolio.positions) != len(positions) or observed != expected):
                return "position_mismatch"
            if any(self.policy.instruments.get(ticker) != row.instrument for ticker, row in owned_by_ticker.items()):
                return "instrument_changed"
            broker_positions = {pos.positionID: pos for pos in portfolio.positions}
            for position in positions:
                observed_position = broker_positions[position.position_id]
                direction = observed_position.isBuy
                leverage = observed_position.leverage
                if (direction == position.short or leverage not in (None, position.leverage or 1)
                        or (position.leverage is not None and (direction is None or leverage is None))):
                    return "position_mismatch"

            loss_limit, daily_room, drawdown_room = self._loss_room(conn, portfolio, now)
            risk_revision, assigned_room, assigned_reason = demo_risk.limits_for_cycle(conn, self.policy, portfolio, now)
            entry_block = loss_limit or (assigned_reason if assigned_room < self.policy.reserve else None)
            buy_amount, buy_problem = (None, entry_block) if entry_block is not None else self._size_buy(
                portfolio, daily_room, drawdown_room, min(self._budget_room(conn, now), assigned_room),
            )
            candidates = {}
            decisions = {}
            previous_bars = {}
            daily_upside = {}
            run_id = ulid()
            for ticker in watched:
                bar = bars.get(ticker)
                instrument = self.policy.instruments[ticker]
                rate = market.get(instrument)
                if ticker not in TICKERS and not equities_open:
                    decisions[ticker] = ("HOLD", "market_closed", bar, None)
                    continue
                if rate is None:
                    decisions[ticker] = ("HOLD", "broker_data_unavailable", bar, None)
                    continue
                prior = conn.execute(
                    "SELECT closed_at, price FROM toshi_demo_last_bar WHERE ticker = ?", [ticker],
                ).fetchone()
                previous_bars[ticker] = prior
                position = owned_by_ticker.get(ticker)
                short = position.short if position else False
                allow_short = any(option.action == "SELL" for option in self.policy.trade_options.get(ticker, ()))
                action, reason = decide(bar, prior, position.entry if position else None, check_protection=False,
                                        short=short, allow_short=allow_short)
                if position:
                    direction = -1 if short else 1
                    close_price = rate.ask if short else rate.bid
                    stop, target = (position.stop_loss, position.take_profit) if position.leverage else (
                        position.entry * (1 - STOP_LOSS), position.entry * (1 + TAKE_PROFIT),
                    )
                    if direction * close_price <= direction * stop:
                        action, reason = "CLOSE", "broker_stop_loss"
                    elif direction * close_price >= direction * target:
                        action, reason = "CLOSE", "broker_take_profit"

                if ticker not in TICKERS and position is None:
                    reason = "rank_unavailable"
                    if ticker in ranks and entry_window:
                        _, ranked_on = ranks[ticker]
                        option, = self.policy.trade_options[ticker]
                        signal, reason = daily_stock_signal(conn, ticker, ranked_on, rate.ask, option.take_profit_pct)
                        if signal is not None:
                            daily_upside[ticker] = signal * 100
                            if buy_problem is not None:
                                reason = buy_problem
                            elif conn.execute(
                                "SELECT 1 FROM orders WHERE mode = ? AND intent_id = ?",
                                [MODE, f"{STRATEGY}:daily:{ticker}:{ranked_on.isoformat()}:BUY"],
                            ).fetchone():
                                reason = "daily_entry_already_processed"
                            elif (rate.ask - rate.bid) / rate.bid > MAX_SPREAD:
                                reason = "admission_limit"
                            else:
                                strength = signal - (rate.ask - rate.bid) / rate.ask
                                entry = self._entry_order(ticker, "BUY", buy_amount, signal, strength, rate.ask)
                                if entry is not None:
                                    order, score = entry
                                    candidates[ticker] = (now, order, (False, score))
                                    decisions[ticker] = ("BUY", "positive_net_daily_signal", None, rate)
                                    continue
                                reason = "no_signal_after_costs"
                    elif not entry_window:
                        reason = "daily_entry_window_closed"
                    decisions[ticker] = ("HOLD", reason, None, rate)
                    continue

                if action in ("BUY", "SELL"):
                    entry_price = rate.ask if action == "BUY" else rate.bid
                    if ticker not in TICKERS and ticker not in ranks:
                        action, reason = "HOLD", "rank_unavailable"
                    elif buy_problem is not None:
                        action, reason = "HOLD", buy_problem
                    elif ((rate.ask - rate.bid) / rate.bid > MAX_SPREAD
                            or abs(entry_price / bar[1] - 1) > MAX_PRICE_DIVERGENCE
                            or bar[0] + MAX_BAR_AGE <= now):
                        action, reason = "HOLD", "admission_limit"
                    else:
                        signal = abs(bar[1] / prior[1] - 1)
                        strength = signal - (rate.ask - rate.bid) / rate.ask
                        if strength <= 0:
                            action, reason = "HOLD", "spread_exceeds_signal"
                        else:
                            entry = self._entry_order(ticker, action, buy_amount, signal, strength, entry_price)
                            if entry is None:
                                action, reason = "HOLD", "no_product_after_costs"
                            else:
                                order, score = entry
                                candidates[ticker] = (bar[0], order, (False, score))
                elif action == "CLOSE":
                    # Para proteger una posición, el precio reciente de eToro
                    # puede justificar un cierre incluso con Yahoo atrasado.
                    stamp = bar[0] if reason in ("negative_momentum", "positive_momentum") else now
                    if stamp + MAX_BAR_AGE <= now:
                        action, reason = "HOLD", "stale_close_signal"
                    else:
                        urgency = {"broker_stop_loss": 3, "broker_take_profit": 2}.get(reason, 1)
                        candidates[ticker] = (stamp, Close(
                            instrument_id=instrument, position_id=position.position_id, units=position.units,
                            position_side="short" if short else None,
                        ), (True, urgency))

                if bar and (prior is None or bar[0] > prior[0]):
                    conn.execute("""
                        INSERT INTO toshi_demo_last_bar VALUES (?, ?, ?) ON CONFLICT (ticker)
                        DO UPDATE SET closed_at = excluded.closed_at, price = excluded.price
                    """, [ticker, *bar])
                decisions[ticker] = (action, reason, bar, rate)

            selected = max(candidates, key=lambda ticker: candidates[ticker][2], default=None)
            for ticker, (action, reason, bar, rate) in decisions.items():
                if ticker in candidates and ticker != selected:
                    action, reason = "HOLD", "other_signal_prioritized"
                evidence = {"bid": rate.bid, "ask": rate.ask} if rate else {}
                if risk_revision:
                    evidence["risk_revision"] = risk_revision
                if ticker in ranks:
                    score, ranked_on = ranks[ticker]
                    evidence["ranking_date"] = ranked_on.isoformat()
                    if self.policy.stock_rank_by_momentum:
                        evidence["momentum_5_sessions_pct"] = score * 100
                    else:
                        evidence["ranking_score"] = score
                if ticker in daily_upside:
                    evidence["daily_upside_pct"] = daily_upside[ticker]
                if ticker == selected and isinstance(candidates[ticker][1], OpenOrder):
                    order = candidates[ticker][1]
                    evidence.update(leverage=order.leverage or 1, margin_usd=order.usd,
                                    exposure_usd=order.usd * (order.leverage or 1), settlement=order.settlement)
                if bar:
                    evidence.update(bar_closed_at=bar[0].isoformat(), price=bar[1])
                if ticker in TICKERS:
                    previous_bar, momentum_30m = momentum_evidence(
                        conn, MODE, ticker, bar, previous_bars.get(ticker),
                        now=now, has_position=ticker in owned_by_ticker,
                    )
                    evidence.update(previous_bar=previous_bar, momentum_30m=momentum_30m)
                conn.execute("""
                    INSERT INTO decision_log
                        (decision_id, run_id, logged_at, mode, strategy_id, ticker, decision,
                         reason_code, context)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, [f"{run_id}:{ticker}", run_id, now, MODE, STRATEGY, ticker, action, reason,
                      json.dumps(evidence)])
        if selected is None:
            return "hold"
        stamp, order, _ = candidates[selected]
        return selected, stamp, order, risk_revision

    def _loss_room(self, conn, portfolio: Portfolio, now) -> tuple[str | None, float, float]:
        broker_equity = portfolio.equity
        if broker_equity is None:
            return "equity_unavailable", 0.0, 0.0
        peak, baseline, previous_day, previous_rule = conn.execute("""
            SELECT peak_equity, day_start_equity, day_start_date, halt_rule
            FROM bot_state WHERE mode = ?
        """, [MODE]).fetchone()
        today = now.date()
        if previous_day is not None and today < previous_day:
            return "risk_clock_reversed", 0.0, 0.0
        if previous_day != today or baseline is None:
            latest = conn.execute("""
                SELECT equity FROM portfolio_snapshots WHERE mode = ? AND snapshot_at < ?
                ORDER BY snapshot_at DESC LIMIT 1
            """, [MODE, now]).fetchone()
            baseline = latest[0] if latest else broker_equity
            if previous_rule == "daily_loss_limit":
                previous_rule = None
        first = conn.execute("""
            SELECT equity FROM portfolio_snapshots WHERE mode = ?
            ORDER BY snapshot_at LIMIT 1
        """, [MODE]).fetchone()
        anchor = first[0] if first else broker_equity
        capital = self.policy.experimental_capital_usd
        if capital is None:
            project_equity = broker_equity
            daily_capital = max(0, baseline)
            initial_equity = anchor
        else:
            project_equity = capital + (broker_equity - anchor)
            daily_capital = capital
            initial_equity = capital
        peak = max(peak if peak is not None else initial_equity, project_equity)
        if peak <= 0:
            return "equity_unavailable", 0.0, 0.0
        drawdown = (peak - project_equity) / peak * 100
        day_loss, = conn.execute("""
            WITH observations AS (
                SELECT snapshot_at, equity FROM portfolio_snapshots
                WHERE mode = ? AND snapshot_at >= date_trunc('day', ?::TIMESTAMP)
                  AND snapshot_at < ?
                UNION ALL SELECT ?, ?
            ), moves AS (
                SELECT equity, lag(equity, 1, ?) OVER (ORDER BY snapshot_at) AS previous
                FROM observations
            )
            SELECT sum(greatest(previous - equity, 0)) FROM moves
        """, [MODE, now, now, now, broker_equity, baseline]).fetchone()
        daily_cap = daily_capital * self.policy.max_daily_loss_pct / 100
        drawdown_floor = peak * (1 - self.policy.max_drawdown_pct / 100)
        rule = None
        if previous_rule == "drawdown_limit" or drawdown >= self.policy.max_drawdown_pct:
            rule = "drawdown_limit"
        elif previous_rule == "daily_loss_limit" or day_loss >= daily_cap:
            rule = "daily_loss_limit"

        conn.execute("""
            UPDATE bot_state SET peak_equity = ?, day_start_equity = ?, day_start_date = ?,
                halt_rule = ? WHERE mode = ?
        """, [peak, baseline, today, rule, MODE])
        conn.execute("""
            INSERT INTO portfolio_snapshots (snapshot_at, mode, strategy_id, cash, equity,
                n_positions, peak_equity, drawdown_pct, pnl_day, pnl_total)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
        """, [now, MODE, STRATEGY, portfolio.credit, broker_equity, len(portfolio.positions),
              peak, drawdown, broker_equity - baseline, broker_equity - anchor])
        open_exposure = sum(max(0, pos.amount * (pos.leverage or 1)
                                + (-1 if pos.isBuy is False else 1) * pos.unrealizedPnL.pnL)
                            for pos in portfolio.positions)
        open_reserve = (open_exposure * (1 + self.policy.cost_reserve_pct / 100)
                        + len(portfolio.positions) * self.policy.cost_reserve_usd)
        return rule, daily_cap - day_loss - open_reserve, project_equity - drawdown_floor - open_reserve

    def _size_buy(
        self, portfolio: Portfolio, daily_room: float, drawdown_room: float, gross_budget: float,
    ) -> tuple[float | None, str | None]:
        if daily_room < self.policy.reserve:
            return None, "daily_loss_headroom"
        if drawdown_room <= self.policy.reserve:
            return None, "drawdown_headroom"
        equity = portfolio.equity
        if equity is None:
            return None, "equity_unavailable"
        position_cap = self.policy.position_cap(equity)
        if position_cap < self.policy.reserve:
            return None, "position_limit"
        trade_risk = self.policy.trade_risk_cap(equity)
        if trade_risk < self.policy.reserve:
            return None, "trade_risk_limit"
        if min(gross_budget, portfolio.credit) < self.policy.reserve:
            return None, "admission_limit"
        if self.policy.order_usd is not None:
            return self.policy.order_usd, None
        gross = min(daily_room, drawdown_room - float(CENT), position_cap,
                    trade_risk, gross_budget, portfolio.credit)
        nominal = self.policy.nominal_from_limit(gross)
        if self.policy.gateway_cap_usd is not None:
            nominal = min(self.policy.gateway_cap_usd, nominal)
        if nominal < self.policy.minimum_nominal:
            return None, "below_broker_minimum"
        return nominal, None

    def _budget_room(self, conn, now) -> float:
        # Presupuesto bruto acumulado. Las ventas, los beneficios y los
        # rechazos no reponen el presupuesto automáticamente.
        daily = self.policy.daily_budget_usd
        cumulative = self.policy.total_budget_usd
        if daily is None and cumulative is None:
            return float("inf")
        day, total = conn.execute("""
            WITH openings AS (
                SELECT submitted_at, (raw::JSON->>'cost_reserve_usd')::DOUBLE AS cost_reserve,
                    (raw::JSON->'order'->>'usd')::DOUBLE * coalesce((raw::JSON->'order'->>'leverage')::INTEGER, 1)
                        AS exposure
                FROM orders WHERE mode = ? AND submitted_at IS NOT NULL
                  AND coalesce(raw::JSON->'order'->>'action', CASE WHEN side = 'buy' THEN 'BUY' END) IN ('BUY', 'SELL')
                  AND status <> 'cancelled'
            ), reserves AS (
                SELECT submitted_at, exposure + coalesce(cost_reserve, ? + exposure * ? / 100) AS reserved
                FROM openings
            )
            SELECT coalesce(sum(reserved) FILTER (WHERE submitted_at >= date_trunc('day', ?::TIMESTAMP)), 0),
                   coalesce(sum(reserved), 0)
            FROM reserves
        """, [MODE, self.policy.cost_reserve_usd, self.policy.cost_reserve_pct, now]).fetchone()
        return min(daily - day if daily is not None else float("inf"),
                   cumulative - total if cumulative is not None else float("inf"))


def _require_variables(*names: str) -> None:
    missing = [name for name in names if not os.environ.get(name, "").strip()]
    if missing:
        raise ConfigurationError("faltan variables del servicio (" + ", ".join(missing) + ")")


def configured_gateway() -> OpenClawDemo:
    _require_variables("TOSHI_DEMO_GATEWAY_SECRET")
    try:
        return OpenClawDemo(os.environ.get("TOSHI_DEMO_GATEWAY_URL", "http://127.0.0.1:18789"),
                            os.environ["TOSHI_DEMO_GATEWAY_SECRET"])
    except ValueError:
        raise ConfigurationError("TOSHI_DEMO_GATEWAY_URL no es una URL base válida") from None


def configured_policy() -> Policy:
    env = os.environ
    _require_variables("TOSHI_DEMO_POLICY")
    try:
        config = Path(env["TOSHI_DEMO_POLICY"]).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise ConfigurationError("no se pudo leer el archivo de TOSHI_DEMO_POLICY") from None
    try:
        return Policy.model_validate_json(config)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False, include_context=False)
        fields = sorted({error["loc"][0] for error in errors
                         if error["loc"] and error["loc"][0] in Policy.model_fields})
        details = "(" + ", ".join(fields) + ")" if fields else "(estructura o límites)"
        raise ConfigurationError(f"la política Demo contiene campos ausentes o inválidos {details}") from None


def configured_cycle() -> DemoCycle:
    env = os.environ
    _require_variables("TOSHI_DEMO_POLICY", "TOSHI_DEMO_GATEWAY_SECRET",
                       "TOSHI_ETORO_APP_KEY", "TOSHI_ETORO_USER_KEY")
    policy = configured_policy()
    bearer = env["TOSHI_DEMO_GATEWAY_SECRET"]
    app, user = env["TOSHI_ETORO_APP_KEY"], env["TOSHI_ETORO_USER_KEY"]
    binding = hmac.new(bearer.encode(), (app + "\0" + user).encode(), hashlib.sha256).hexdigest()
    gateway = configured_gateway()
    market = EtoroDemoMarket(app, user, account_id=policy.account_id, customer_id=policy.customer_id)
    return DemoCycle(policy, gateway, market, binding=binding)
