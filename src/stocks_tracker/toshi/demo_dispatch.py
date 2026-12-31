"""Cola de despacho Demo. El Gateway acusa recibo; la conciliación lee eToro."""

from __future__ import annotations

import json
import math
import os
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

import requests
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from ..core import db
from ..core.timeutils import utcnow
from .storage import transaction

MODE = "toshi_etoro_demo"
ROUTE = "/toshi/demo/orders"
PositiveNumber = Annotated[float, Field(gt=0, allow_inf_nan=False, strict=True)]
PositiveID = Annotated[int, Field(gt=0, le=2**53 - 1, strict=True)]
Leverage = Annotated[int, Field(gt=0, le=2**31 - 1, strict=True)]


class _Order(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account: Literal["demo"] = "demo"
    instrument_id: Annotated[int, Field(gt=0, le=2**31 - 1, strict=True)]


class OpenOrder(_Order):
    usd: PositiveNumber
    stop_loss: PositiveNumber
    take_profit: PositiveNumber
    leverage: Leverage | None = None
    settlement: Literal["real", "cfd"] | None = None
    cost_limit_usd: PositiveNumber | None = None

    @model_validator(mode="after")
    def check_product(self) -> OpenOrder:
        fields = (self.leverage, self.settlement, self.cost_limit_usd)
        if None in fields and fields != (None, None, None):
            raise ValueError("El producto requiere liquidación, multiplicador y límite de costes")
        if self.settlement == "real" and self.leverage != 1:
            raise ValueError("Solo se admite contado a x1")
        if not math.isfinite(self.usd * (self.leverage or 1)):
            raise ValueError("La exposición debe ser finita")
        return self


class Buy(OpenOrder):
    action: Literal["BUY"] = "BUY"

    @model_validator(mode="after")
    def check_protection(self) -> Buy:
        if self.stop_loss >= self.take_profit:
            raise ValueError("El stop de compra debe quedar por debajo del objetivo")
        return self


class Sell(OpenOrder):
    action: Literal["SELL"] = "SELL"
    leverage: Leverage
    settlement: Literal["cfd"] = "cfd"

    @model_validator(mode="after")
    def check_protection(self) -> Sell:
        if self.stop_loss <= self.take_profit:
            raise ValueError("El stop del corto debe quedar por encima del objetivo")
        return self


class Close(_Order):
    action: Literal["CLOSE"] = "CLOSE"
    position_id: PositiveID
    units: PositiveNumber
    position_side: Literal["short"] | None = None


_order = TypeAdapter(Annotated[Buy | Sell | Close, Field(discriminator="action")])


class Acknowledgement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account: Literal["demo"]
    reference_id: UUID
    broker_order_id: PositiveID


class DispatchUncertain(RuntimeError):
    """El estado del envío requiere consulta independiente al bróker."""


class DispatchRefused(RuntimeError):
    """El Gateway verificó que la orden no llegó a enviarse."""


class OpenClawDemo:
    def __init__(self, base_url: str, bearer: str):
        parts = urlsplit(base_url)
        loopback = parts.scheme == "http" and parts.hostname == "127.0.0.1"
        if ((parts.scheme != "https" and not loopback) or not parts.hostname or parts.path not in ("", "/")
                or parts.username is not None or parts.query or parts.fragment or not bearer.strip()):
            raise ValueError("Se requiere una URL base HTTPS o loopback y una credencial del Gateway")
        self._url = base_url.rstrip("/") + ROUTE
        self._headers = {"Authorization": f"Bearer {bearer}"}
        self._loopback = loopback

    def _request(self, method, *, timeout=(3, 10), **kwargs):
        options = dict(headers=self._headers, timeout=timeout, allow_redirects=False, **kwargs)
        if self._loopback:
            with requests.Session() as session:
                session.trust_env = False
                return getattr(session, method)(self._url, **options)
        return getattr(requests, method)(self._url, **options)

    def ready(self, binding: str, instrument_ids: set[int], usd: float) -> bool:
        return self.readiness_problem(binding, instrument_ids, usd, require_write=True) is None

    def readiness_problem(
        self, binding: str | None = None, instrument_ids: set[int] | None = None,
        usd: float | None = None, *, require_write: bool = False,
        account_risk_pct: float | None = None, cost_reserve_usd: float | None = None,
        cost_reserve_pct: float | None = None,
        products: dict[str, dict[str, dict[str, list[int]]]] | None = None,
    ) -> str | None:
        try:
            response = self._request("get")
            if response.status_code != 200:
                return f"la ruta Demo de OpenClaw devolvió HTTP {response.status_code}"
            data = response.json()
            if data["account"] != "demo":
                return "OpenClaw no informó cuenta Demo"
            write_enabled = data.get("write_enabled")
            if not isinstance(write_enabled, bool):
                return "OpenClaw no informó el permiso de envío del complemento Demo"
            if require_write and not write_enabled:
                return "el Gateway Demo está en modo de solo lectura"
            if binding is not None and data["binding"] != binding:
                return "las credenciales de Stocks Tracker y OpenClaw no coinciden"
            maximum = data["max_usd"]
            if account_risk_pct is not None:
                if maximum is not None:
                    return "el Gateway tiene un tope fijo incompatible con la política de saldo Demo"
                if (data.get("max_risk_pct") != account_risk_pct
                        or data.get("cost_reserve_usd") != cost_reserve_usd
                        or data.get("cost_reserve_pct") != cost_reserve_pct):
                    return "el porcentaje o la reserva del Gateway no coinciden con la política de saldo Demo"
            elif maximum is not None or usd is not None or (write_enabled and data.get("max_risk_pct") is None):
                if type(maximum) not in (int, float) or not math.isfinite(maximum) or maximum <= 0:
                    return "OpenClaw no informó un tope Demo válido"
            if usd is not None and maximum < usd:
                return "el nominal de la política supera el tope de OpenClaw"
            instruments = data["instruments"]
            if (not isinstance(instruments, dict) or not instruments
                    or any(instruments.get(str(instrument)) not in ("real", "cfd")
                           for instrument in (instrument_ids or ()))):
                return "faltan instrumentos autorizados en OpenClaw"
            if products is not None and data.get("products", {}) != products:
                return "los productos o los multiplicadores del Gateway no coinciden con la política Demo"
        except requests.RequestException:
            return "no se pudo conectar al Gateway de OpenClaw"
        except (ValueError, TypeError, KeyError, AttributeError):
            return "la respuesta de OpenClaw no cumple el contrato del complemento"
        return None

    def receipt(self, reference: UUID, binding: str) -> Acknowledgement | None:
        """Consulta el acuse persistido; esta ruta solo ejecuta un GET."""
        try:
            response = self._request("get", params={"reference_id": str(reference)})
            if response.status_code != 200:
                return None
            data = response.json()
            if data["binding"] != binding:
                return None
            receipt = Acknowledgement.model_validate(data["receipt"])
            return receipt if receipt.reference_id == reference else None
        except (requests.RequestException, ValueError, TypeError, KeyError):
            return None

    def submit(
        self, order: Buy | Sell | Close, reference: UUID, *, expires_at: datetime
    ) -> Acknowledgement:
        try:
            response = self._request(
                "post",
                timeout=(3, 20) if isinstance(order, OpenOrder) and order.leverage is not None else (3, 10),
                json={
                    "reference_id": str(reference),
                    "expires_at": expires_at.replace(tzinfo=UTC).isoformat(),
                    **order.model_dump(exclude_none=True),
                },
            )
            if response.status_code == 409 and isinstance(order, OpenOrder):
                refusal = json.loads(response.content)
                for code, reason in (("account_risk_rejected", "account_risk"),
                                     ("product_unavailable", "product_unavailable")):
                    if refusal == {"account": "demo", "reference_id": str(reference), "error": code}:
                        raise DispatchRefused(reason)
            if response.status_code not in {200, 202}:
                raise DispatchUncertain("Respuesta no concluyente del Gateway")
            receipt = Acknowledgement.model_validate_json(response.content)
        except (requests.RequestException, ValueError):
            raise DispatchUncertain("Acuse no verificable") from None
        if receipt.reference_id != reference:
            raise DispatchUncertain("Referencia distinta a la orden")
        return receipt


def persist_acknowledgement(receipt: Acknowledgement) -> None:
    with db.connect() as conn:
        conn.execute("""
            UPDATE orders SET status = 'acknowledged', broker_order_id = ?, updated_at = ?
            WHERE mode = ? AND client_order_id = ? AND status = 'claimed' AND broker_order_id IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM orders WHERE mode = ? AND broker_order_id = ? AND client_order_id <> ?
              )
        """, [str(receipt.broker_order_id), utcnow(), MODE, str(receipt.reference_id),
              MODE, str(receipt.broker_order_id), str(receipt.reference_id)])


def enqueue(
    intent_id: str, order: Buy | Sell | Close, *, expires_at: datetime, ticker: str | None = None,
    cost_reserve_usd: float | None = None, risk_revision: int | None = None,
) -> UUID:
    """Persiste la intención aprobada. Su identidad no cambia al volver a procesarla."""
    if not intent_id.strip() or expires_at.tzinfo is not None or expires_at <= utcnow():
        raise ValueError("La intención requiere identidad y vigencia")
    reference = uuid5(NAMESPACE_URL, f"{MODE}:{intent_id}")
    payload = {"order": order.model_dump(exclude_none=True), "expires_at": expires_at.isoformat()}
    if cost_reserve_usd is not None:
        payload["cost_reserve_usd"] = cost_reserve_usd
    if risk_revision is not None:
        payload["risk_revision"] = risk_revision
    buys = isinstance(order, Buy) or (isinstance(order, Close) and order.position_side == "short")
    side = "buy" if buys else "sell"
    with db.connect() as conn:
        saved = conn.execute("""
            INSERT INTO orders (client_order_id, intent_id, mode, broker, ticker, side, order_type,
                                status, updated_at, raw)
            VALUES (?, ?, ?, 'etoro', ?, ?, 'market', 'queued', ?, ?)
            ON CONFLICT DO NOTHING RETURNING client_order_id
        """, [str(reference), intent_id, MODE, ticker, side, utcnow(), json.dumps(payload)]).fetchone()
        if saved is None:
            previous, stored_ticker = conn.execute(
                "SELECT raw, ticker FROM orders WHERE client_order_id = ? AND mode = ?",
                [str(reference), MODE],
            ).fetchone()
            stored = json.loads(previous)
            if ticker != stored_ticker or any(stored.get(key) != value for key, value in payload.items()):
                raise ValueError("La intención ya existe con otro contenido")
    return reference


def dispatch(reference: UUID, gateway: OpenClawDemo, *, stop_file=None) -> str:
    """Reclama antes de llamar al Gateway y conserva pendientes tras desconexiones."""
    now = utcnow()
    with transaction() as conn:
        row = conn.execute("""
            SELECT raw FROM orders WHERE mode = ? AND client_order_id = ? AND status = 'queued'
        """, [MODE, str(reference)]).fetchone()
        if row is None:
            return "not_queued"
        payload = json.loads(row[0])
        order = _order.validate_python(payload["order"])
        expires_at = datetime.fromisoformat(payload["expires_at"])
        if expires_at <= now:
            conn.execute("""
                UPDATE orders SET status = 'expired', updated_at = ?
                WHERE mode = ? AND client_order_id = ? AND status = 'queued'
            """, [now, MODE, str(reference)])
            return "expired"
        # Todos los despachadores, incluso para órdenes distintas, compiten
        # por la misma fila de control antes de reclamar una orden.
        enabled = conn.execute("""
            UPDATE bot_state SET updated_at = ? WHERE mode = ? AND state = 'RUNNING'
            RETURNING mode
        """, [now, MODE]).fetchone()
        if enabled is None:
            return "blocked"
        if isinstance(order, OpenOrder):
            revision, = conn.execute("""
                SELECT coalesce(max(r.revision), 0)
                FROM toshi_demo_risk_history r JOIN bot_state b ON b.rearm_note = r.binding
                WHERE b.mode = ?
            """, [MODE]).fetchone()
            if payload.get("risk_revision", 0) != revision:
                conn.execute("""
                    UPDATE orders SET status = 'cancelled', updated_at = ?, reject_reason = 'risk_policy_changed'
                    WHERE mode = ? AND client_order_id = ? AND status = 'queued'
                """, [now, MODE, str(reference)])
                return "risk_policy_changed"
        claimed = conn.execute("""
            UPDATE orders SET status = 'claimed', submitted_at = ?, updated_at = ?
            WHERE mode = ? AND client_order_id = ? AND status = 'queued'
              AND NOT EXISTS (
                  SELECT 1 FROM orders WHERE mode = ? AND status IN ('claimed', 'acknowledged')
              )
            RETURNING client_order_id
        """, [now, now, MODE, str(reference), MODE]).fetchone()
        if claimed is None:
            return "blocked"
    with db.connect(read_only=True) as conn:
        running = conn.execute(
            "SELECT 1 FROM bot_state WHERE mode = ? AND state = 'RUNNING'", [MODE],
        ).fetchone()
    if running is None or (stop_file is not None and os.path.lexists(stop_file)):
        # A durable claim already exists. Release only this claim, whose POST
        # has not started, while leaving any other in-flight order untouched.
        with db.connect() as conn:
            conn.execute("""
                UPDATE orders SET status = 'cancelled', updated_at = ?, reject_reason = 'STOP'
                WHERE mode = ? AND client_order_id = ? AND status = 'claimed'
            """, [utcnow(), MODE, str(reference)])
        return "stopped"
    try:
        receipt = gateway.submit(order, reference, expires_at=expires_at)
    except DispatchRefused as exc:
        with db.connect() as conn:
            conn.execute("""
                UPDATE orders SET status = 'cancelled', updated_at = ?, reject_reason = ?
                WHERE mode = ? AND client_order_id = ? AND status = 'claimed'
            """, [utcnow(), str(exc), MODE, str(reference)])
        return "gateway_risk_block" if str(exc) == "account_risk" else "gateway_product_block"
    except DispatchUncertain:
        return "uncertain"
    try:
        persist_acknowledgement(receipt)
    except db.AlmacenOcupado:
        return "uncertain"
    return "acknowledged"
