"""Lecturas de cartera y cotizaciones para admisión de órdenes Demo."""

import math
from datetime import UTC, datetime

from pydantic import AliasChoices, BaseModel, Field, StrictBool, ValidationError

from .demo_dispatch import Leverage, PositiveID, PositiveNumber
from .demo_lookup import EtoroDemoLookup


class _UnrealizedPnL(BaseModel):
    pnL: float = Field(allow_inf_nan=False, strict=True)


class Position(BaseModel):
    positionID: PositiveID = Field(validation_alias=AliasChoices("positionID", "positionId"))
    instrumentID: PositiveID = Field(validation_alias=AliasChoices("instrumentID", "instrumentId"))
    units: PositiveNumber
    isBuy: StrictBool | None = None
    leverage: Leverage | None = None
    amount: float | None = Field(default=None, ge=0, allow_inf_nan=False, strict=True)
    unrealizedPnL: _UnrealizedPnL | None = None


class Portfolio(BaseModel):
    credit: float = Field(ge=0, allow_inf_nan=False, strict=True)
    positions: list[Position]
    orders: list[dict]
    ordersForOpen: list[dict]
    ordersForClose: list[dict]
    mirrors: list[dict] = Field(default_factory=list)

    @property
    def busy(self) -> bool:
        return bool(self.orders or self.ordersForOpen or self.ordersForClose or self.mirrors)

    @property
    def equity(self) -> float | None:
        # Para una cuenta dedicada sin órdenes pendientes ni copia social.
        if self.busy:
            return None
        equity = self.credit
        for position in self.positions:
            if position.amount is None or position.unrealizedPnL is None:
                return None
            equity += position.amount + position.unrealizedPnL.pnL
        return equity if math.isfinite(equity) else None


class _PortfolioResponse(BaseModel):
    clientPortfolio: Portfolio


class Quote(BaseModel):
    instrumentId: PositiveID
    quoteType: str
    date: datetime
    bid: PositiveNumber
    ask: PositiveNumber

    def problem(self, now: datetime) -> str | None:
        if self.quoteType != "realtime":
            return "cotización no marcada como tiempo real"
        if self.bid > self.ask:
            return "diferencial invertido"
        stamp = self.date.replace(tzinfo=UTC) if self.date.tzinfo is None else self.date
        age_seconds = (now.replace(tzinfo=UTC) - stamp).total_seconds()
        if not 0 <= age_seconds <= 60:
            return f"antigüedad {age_seconds:.1f} s fuera del intervalo de 0 a 60 s"
        return None


class _QuoteResponse(BaseModel):
    results: list[Quote]


class EtoroDemoMarket(EtoroDemoLookup):
    def portfolio(self) -> Portfolio | None:
        raw = self._get("/api/v1/trading/info/demo/pnl")
        if raw is not None:
            try:
                return _PortfolioResponse.model_validate_json(raw).clientPortfolio
            except ValidationError:
                pass
        return None

    def quotes(self, ids: set[int]) -> dict[int, Quote]:
        raw = self._get("/api/v2/market-data/rates",
                        params={"instrumentIds": ",".join(map(str, sorted(ids)))})
        if raw is not None:
            try:
                rows = _QuoteResponse.model_validate_json(raw).results
                if len(rows) == len(ids) and {q.instrumentId for q in rows} == ids:
                    return {q.instrumentId: q for q in rows}
            except ValidationError:
                pass
        return {}
