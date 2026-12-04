"""Cola de despacho Demo. El Gateway acusa recibo; la conciliación lee eToro."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

import requests
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from ..core import db
from ..core.timeutils import utcnow
from .storage import transaction

MODE = "toshi_etoro_demo"
ROUTE = "/toshi/demo/orders"
PositiveNumber = Annotated[float, Field(gt=0, allow_inf_nan=False, strict=True)]
PositiveID = Annotated[int, Field(gt=0, le=2**53 - 1, strict=True)]


class _Order(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account: Literal["demo"] = "demo"
    instrument_id: Annotated[int, Field(gt=0, le=2**31 - 1, strict=True)]


class Buy(_Order):
    action: Literal["BUY"] = "BUY"
    usd: PositiveNumber
    stop_loss: PositiveNumber
    take_profit: PositiveNumber

    @model_validator(mode="after")
    def check_protection(self) -> Buy:
        if self.stop_loss >= self.take_profit:
            raise ValueError("El stop de compra debe quedar por debajo del objetivo")
        return self


class Close(_Order):
    action: Literal["CLOSE"] = "CLOSE"
    position_id: PositiveID
    units: PositiveNumber


_order = TypeAdapter(Annotated[Buy | Close, Field(discriminator="action")])


class Acknowledgement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account: Literal["demo"]
    reference_id: UUID
    broker_order_id: PositiveID


class DispatchUncertain(RuntimeError):
    """El estado del envío requiere consulta independiente al bróker."""


class OpenClawDemo:
    def __init__(self, base_url: str, bearer: str):
        parts = urlsplit(base_url)
        if (parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/")
                or parts.username is not None or parts.query or parts.fragment or not bearer.strip()):
            raise ValueError("Se requiere una URL HTTPS base y una credencial del Gateway")
        self._url = base_url.rstrip("/") + ROUTE
        self._bearer = bearer

    def submit(
        self, order: Buy | Close, reference: UUID, *, expires_at: datetime
    ) -> Acknowledgement:
        try:
            response = requests.post(
                self._url,
                headers={"Authorization": f"Bearer {self._bearer}"},
                json={
                    "reference_id": str(reference),
                    "expires_at": expires_at.replace(tzinfo=UTC).isoformat(),
                    **order.model_dump(),
                },
                timeout=(3, 10),
                allow_redirects=False,
            )
            if response.status_code not in {200, 202}:
                raise DispatchUncertain("Respuesta no concluyente del Gateway")
            receipt = Acknowledgement.model_validate_json(response.content)
        except (requests.RequestException, ValidationError):
            raise DispatchUncertain("Acuse no verificable") from None
        if receipt.reference_id != reference:
            raise DispatchUncertain("Referencia distinta a la orden")
        return receipt


def enqueue(intent_id: str, order: Buy | Close, *, expires_at: datetime) -> UUID:
    """Persiste la intención aprobada. Su identidad no cambia al volver a procesarla."""
    if not intent_id.strip() or expires_at.tzinfo is not None or expires_at <= utcnow():
        raise ValueError("La intención requiere identidad y vigencia")
    reference = uuid5(NAMESPACE_URL, f"{MODE}:{intent_id}")
    payload = {"order": order.model_dump(), "expires_at": expires_at.isoformat()}
    side = "buy" if isinstance(order, Buy) else "sell"
    with db.connect() as conn:
        saved = conn.execute("""
            INSERT INTO orders (client_order_id, intent_id, mode, broker, side, order_type,
                                status, updated_at, raw)
            VALUES (?, ?, ?, 'etoro', ?, 'market', 'queued', ?, ?)
            ON CONFLICT DO NOTHING RETURNING client_order_id
        """, [str(reference), intent_id, MODE, side, utcnow(), json.dumps(payload)]).fetchone()
        if saved is None:
            previous, = conn.execute(
                "SELECT raw FROM orders WHERE client_order_id = ? AND mode = ?",
                [str(reference), MODE],
            ).fetchone()
            stored = json.loads(previous)
            if any(stored.get(key) != value for key, value in payload.items()):
                raise ValueError("La intención ya existe con otro contenido")
    return reference


def dispatch(reference: UUID, gateway: OpenClawDemo) -> str:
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
    try:
        receipt = gateway.submit(order, reference, expires_at=expires_at)
    except DispatchUncertain:
        return "uncertain"
    with db.connect() as conn:
        conn.execute("""
            UPDATE orders SET status = 'acknowledged', broker_order_id = ?, updated_at = ?
            WHERE mode = ? AND client_order_id = ? AND status = 'claimed'
        """, [str(receipt.broker_order_id), utcnow(), MODE, str(reference)])
    return "acknowledged"
