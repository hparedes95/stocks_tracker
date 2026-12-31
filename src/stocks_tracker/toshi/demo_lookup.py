"""Lectura de evidencia de eToro Demo asociada a un despacho persistido."""

from __future__ import annotations

import json
from datetime import UTC, date
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

import requests
from pydantic import AwareDatetime, BaseModel, Field, StrictBool, TypeAdapter, ValidationError

from ..core import db
from ..core.observability import emit
from ..core.timeutils import utcnow
from .demo_dispatch import (
    MODE,
    Close,
    Leverage,
    OpenOrder,
    PositiveID,
    PositiveNumber,
    Sell,
    _order,
)
from .storage import transaction

_MAX_REPORTED_AMOUNT_SHORTFALL = Decimal("0.05")


class _Status(BaseModel):
    id: PositiveID


class _Execution(BaseModel):
    orderId: PositiveID
    executionTime: AwareDatetime
    units: PositiveNumber
    avgPrice: PositiveNumber


class _OpenedPosition(BaseModel):
    positionId: PositiveID
    openingData: _Execution


class _Asset(BaseModel):
    instrumentId: PositiveID
    leverage: Leverage
    side: Literal["long", "short"]
    settlementType: str | None = None


class _OpenReport(BaseModel):
    accountId: PositiveID
    orderId: PositiveID
    referenceId: UUID | None = None
    status: _Status
    action: Literal["open"]
    transaction: Literal["buy", "sellShort"]
    asset: _Asset
    requestedAmount: PositiveNumber
    positionExecutions: list[_OpenedPosition] = Field(max_length=1)


class _ClosedPosition(BaseModel):
    positionID: PositiveID
    occurred: AwareDatetime
    units: PositiveNumber
    rate: PositiveNumber


class _CloseReport(BaseModel):
    CID: PositiveID
    orderID: PositiveID
    referenceID: UUID | None = None
    statusID: PositiveID
    instrumentID: PositiveID
    positions: list[_ClosedPosition] = Field(max_length=1)


class VerifiedFill(BaseModel):
    broker_order_id: PositiveID | None
    position_id: PositiveID
    units: PositiveNumber
    price: PositiveNumber
    occurred: AwareDatetime


class ClosedTrade(BaseModel):
    positionId: PositiveID
    instrumentId: PositiveID
    orderId: PositiveID
    isBuy: StrictBool
    units: PositiveNumber
    openRate: PositiveNumber
    closeRate: PositiveNumber
    closeTimestamp: AwareDatetime
    netProfit: float | None = Field(default=None, allow_inf_nan=False)


class HistoryCloseFill(VerifiedFill):
    broker_order_id: None = None
    trade: ClosedTrade


_trade_history = TypeAdapter(list[ClosedTrade])


class EtoroDemoLookup:
    def __init__(self, app_key: str, user_key: str, *, account_id: int, customer_id: int):
        if not app_key.strip() or not user_key.strip() or min(account_id, customer_id) <= 0:
            raise ValueError("Se requiere la identidad y las credenciales de lectura Demo")
        self._app_key = app_key
        self._user_key = user_key
        self._account_id = account_id
        self._customer_id = customer_id

    def _get(self, path: str, *, params: dict | None = None) -> bytes | None:
        try:
            response = requests.get(
                "https://public-api.etoro.com" + path,
                params=params,
                headers={"x-api-key": self._app_key, "x-user-key": self._user_key,
                         "x-request-id": str(uuid4())},
                timeout=(3, 10),
                allow_redirects=False,
            )
        except requests.RequestException:
            return None
        return response.content if response.status_code == 200 else None

    def inspect(self, reference: UUID) -> VerifiedFill | None:
        """Obtiene evidencia identificable de un fill completo, sin modificar la cola."""
        with db.connect(read_only=True) as conn:
            row = conn.execute("""
                SELECT raw, broker_order_id, submitted_at FROM orders WHERE client_order_id = ? AND mode = ?
                  AND status IN ('claimed', 'acknowledged')
            """, [str(reference), MODE]).fetchone()
        if row is None:
            return None
        order = _order.validate_python(json.loads(row[0])["order"])
        known_id = int(row[1]) if row[1] else None

        def pending(reason: str) -> None:
            emit("toshi.demo_reconciliation_pending", level="warning", reason=reason,
                 reference=str(reference), broker_order_id=known_id, action=order.action)

        try:
            if isinstance(order, OpenOrder):
                params = {"orderId": known_id} if known_id is not None else {"referenceId": str(reference)}
                raw = self._get("/api/v2/trading/info/demo/orders:lookup",
                                params=params)
                if raw is None and known_id is not None:
                    raw = self._get("/api/v2/trading/info/demo/orders:lookup",
                                    params={"referenceId": str(reference)})
                if raw is None:
                    return pending("open_report_unavailable")
                open_report = _OpenReport.model_validate_json(raw)
                short = isinstance(order, Sell)
                shortfall = Decimal(str(order.usd)) - Decimal(str(open_report.requestedAmount))
                amount_matches = shortfall == 0 or (
                    known_id == open_report.orderId and 0 < shortfall <= _MAX_REPORTED_AMOUNT_SHORTFALL
                )
                if (open_report.status.id != 3 or open_report.accountId != self._account_id
                        or open_report.asset.instrumentId != order.instrument_id
                        or open_report.transaction != ("sellShort" if short else "buy")
                        or open_report.asset.side != ("short" if short else "long")
                        or open_report.asset.leverage != (order.leverage or 1)
                        or (order.settlement is not None and open_report.asset.settlementType != order.settlement)
                        or not amount_matches
                        or open_report.referenceId not in (None, reference)
                        or known_id not in (None, open_report.orderId)
                        or len(open_report.positionExecutions) != 1):
                    if open_report.status.id != 3:
                        return pending("opening_not_filled")
                    return pending("opening_report_mismatch" if amount_matches else "opening_amount_mismatch")
                position, = open_report.positionExecutions
                fill = position.openingData
                if fill.orderId != open_report.orderId:
                    return pending("opening_execution_order_mismatch")
                return VerifiedFill(broker_order_id=open_report.orderId,
                                    position_id=position.positionId, units=fill.units,
                                    price=fill.avgPrice, occurred=fill.executionTime)
            if known_id is None:
                fill = self._inspect_close_history(order, row[2])
                return fill if fill is not None else pending("missing_verified_close_history")
            raw = self._get(f"/api/v1/trading/info/demo/close-orders/{known_id}")
            if raw is None:
                return pending("close_report_unavailable")
            close_report = _CloseReport.model_validate_json(raw)
            if (close_report.statusID != 3 or close_report.CID != self._customer_id
                    or close_report.instrumentID != order.instrument_id
                    or close_report.orderID != known_id or close_report.referenceID not in (None, reference)
                    or len(close_report.positions) != 1):
                return pending("closing_not_filled" if close_report.statusID != 3 else "closing_report_mismatch")
            closed, = close_report.positions
            if closed.positionID != order.position_id or closed.units != order.units:
                return pending("closing_position_or_units_mismatch")
            return VerifiedFill(broker_order_id=known_id, position_id=closed.positionID,
                                units=closed.units, price=closed.rate, occurred=closed.occurred)
        except ValidationError:
            return pending("invalid_broker_report")

    def _inspect_close_history(self, order: Close, submitted_at) -> HistoryCloseFill | None:
        if submitted_at is None:
            return None
        with db.connect(read_only=True) as conn:
            openings = conn.execute("""
                SELECT broker_order_id, filled_qty, filled_avg_price, filled_at,
                       raw::JSON->'order'->>'action'
                FROM orders WHERE mode = ? AND status = 'filled'
                  AND (raw::JSON->'order'->>'action') IN ('BUY', 'SELL')
                  AND (raw::JSON->'verified_fill'->>'position_id') = ?
                  AND (raw::JSON->'order'->>'instrument_id') = ?
            """, [MODE, str(order.position_id), str(order.instrument_id)]).fetchall()
        if len(openings) != 1:
            return None
        broker_id, units, price, opened_at, action = openings[0]
        if not broker_id or units != order.units or opened_at is None or opened_at > submitted_at:
            return None
        matches = [trade for trade in self.closed_trades(submitted_at.date())
                   if trade.positionId == order.position_id]
        if len(matches) != 1:
            return None
        trade, = matches
        if (str(trade.orderId) != broker_id or trade.instrumentId != order.instrument_id
                or trade.isBuy != (action == "BUY") or trade.units != units or trade.openRate != price
                or trade.closeTimestamp.astimezone(UTC).replace(tzinfo=None) < submitted_at):
            return None
        return HistoryCloseFill(position_id=trade.positionId, units=trade.units,
                                price=trade.closeRate, occurred=trade.closeTimestamp, trade=trade)

    def closed_trades(self, since: date) -> list[ClosedTrade]:
        raw = self._get("/api/v1/trading/info/demo/trade/history",
                        params={"minDate": since.isoformat() + "T00:00:00Z", "page": 1, "pageSize": 100})
        if raw is not None:
            try:
                return _trade_history.validate_json(raw)
            except ValidationError:
                pass
        return []

    def reconcile(self, reference: UUID) -> bool:
        """Asienta únicamente un fill completo confirmado por la consulta eToro."""
        fill = self.inspect(reference)
        if fill is None:
            return False

        order_id = str(reference)
        broker_id = str(fill.broker_order_id) if fill.broker_order_id is not None else None
        occurred = fill.occurred.astimezone(UTC).replace(tzinfo=None)
        now = utcnow()
        if occurred > now:
            return False
        evidence = {"verified_fill": fill.model_dump(mode="json", exclude={"trade"})}
        if isinstance(fill, HistoryCloseFill):
            evidence["broker_trade_history"] = fill.trade.model_dump(mode="json")
        with transaction() as conn:
            order = conn.execute("""
                UPDATE orders SET status = 'filled', broker_order_id = ?, filled_qty = ?,
                    filled_avg_price = ?, filled_at = ?, updated_at = ?,
                    raw = json_merge_patch(raw, ?)::VARCHAR
                WHERE mode = ? AND client_order_id = ? AND status IN ('claimed', 'acknowledged')
                    AND submitted_at <= ?
                    AND (broker_order_id IS NULL OR broker_order_id = ?)
                    AND NOT EXISTS (
                        SELECT 1 FROM orders WHERE mode = ? AND broker_order_id = ?
                          AND client_order_id <> ?
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM orders WHERE ? AND mode = ? AND status = 'filled'
                          AND (raw::JSON->'order'->>'action') = 'CLOSE'
                          AND (raw::JSON->'verified_fill'->>'position_id') = ?
                    )
                RETURNING ticker, side
            """, [
                broker_id, fill.units, fill.price, occurred, now,
                json.dumps(evidence),
                MODE, order_id, occurred, broker_id, MODE, broker_id, order_id,
                isinstance(fill, HistoryCloseFill), MODE, str(fill.position_id),
            ]).fetchone()
            if order is None:
                return False
            ticker, side = order
            conn.execute("""
                INSERT INTO fills (fill_id, client_order_id, broker_order_id, ticker, side,
                                   qty, price, filled_at, commission, mode)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """, [order_id, order_id, broker_id, ticker, side, fill.units, fill.price, occurred, MODE])
        return True
