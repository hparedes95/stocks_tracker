"""Lecturas de cartera y cotizaciones para admisión de órdenes Demo."""

import math
from datetime import UTC, datetime
from uuid import uuid4

import requests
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
    results: list[object]


class CashEligibility(BaseModel):
    instrument_id: PositiveID
    minimum_margin_usd: PositiveNumber
    minimum_exposure_usd: PositiveNumber
    min_stop_loss_pct: float | None = None
    max_stop_loss_pct: float | None = None
    min_take_profit_pct: float | None = None
    max_take_profit_pct: float | None = None


class EtoroDemoMarket(EtoroDemoLookup):
    def eligible_cash_instruments(self, symbols: list[str]) -> dict[str, CashEligibility] | None:
        if not symbols:
            return {}
        try:
            response = requests.post(
                "https://public-api.etoro.com/api/v2/trading/info/demo/eligibility",
                headers={"x-api-key": self._app_key, "x-user-key": self._user_key, "x-request-id": str(uuid4())},
                json={"symbols": symbols, "currency": "USD"}, timeout=(3, 10), allow_redirects=False,
            )
            if response.status_code != 200:
                return None
            data = response.json()
            if data["currency"] != "USD" or not isinstance(data["eligibilities"], list):
                return None
            eligible = {}
            seen = set()
            for item in data["eligibilities"]:
                symbol = item["symbol"]
                if symbol not in symbols:
                    continue
                if symbol in seen:
                    return None
                seen.add(symbol)
                if (item.get("allowOpenPosition") is not True or item.get("allowClosePosition") is not True
                        or item.get("allowedOrderQuantityType") not in ("Both", "Amount")):
                    continue
                products = [product for product in item["leverageConfigs"]
                            if product.get("direction") == "LONG"
                            and str(product.get("settlementType")).lower() == "real"
                            and 1 in product["leverageValues"]
                            and product.get("isPotential") is False
                            and product.get("allowStopLossTakeProfit") is True]
                if len(products) == 1:
                    product = products[0]
                    eligible[symbol] = CashEligibility(
                        instrument_id=item["instrumentId"], minimum_margin_usd=product["minPositionAmount"],
                        minimum_exposure_usd=item["minPositionExposure"],
                        min_stop_loss_pct=product.get("minStopLossPercentage"),
                        max_stop_loss_pct=product.get("maxStopLossPercentage"),
                        min_take_profit_pct=product.get("minTakeProfitPercentage"),
                        max_take_profit_pct=product.get("maxTakeProfitPercentage"),
                    )
            return eligible
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
            return None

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
        if raw is None:
            return {}
        try:
            rows = _QuoteResponse.model_validate_json(raw).results
        except ValidationError:
            return {}

        quotes = {}
        duplicates = set()
        for row in rows:
            try:
                quote = Quote.model_validate(row)
            except ValidationError:
                continue
            instrument = quote.instrumentId
            if instrument in ids:
                if instrument in quotes:
                    duplicates.add(instrument)
                quotes[instrument] = quote
        return {instrument: quote for instrument, quote in quotes.items() if instrument not in duplicates}
