"""Orientación y preferencias de horizonte para eToro Demo."""

import math
from datetime import timedelta

from ..core.timeutils import utcnow
from .demo_dispatch import MODE
from .demo_equities import ranked_equities
from .engine import TICKERS
from .storage import transaction

HORIZONS = {
    "short": "Corto plazo · días",
    "medium": "Medio plazo · semanas",
    "long": "Largo plazo · meses",
}


def market_recommendations(conn, now):
    ranking = ranked_equities(conn, now, stocks_only=True)
    _, stock_day = next(iter(ranking.values()), (None, None))
    groups = {
        "Acciones": (list(ranking), stock_day, max(8, math.ceil(len(ranking) * 0.6))),
        "Cripto": (list(TICKERS), now.date() - timedelta(days=1), len(TICKERS)),
    }
    result = {}
    for group, (tickers, day, minimum) in groups.items():
        rows = conn.execute("""
            SELECT close, sma20, sma50, sma200 FROM indicators_daily
            WHERE date = ? AND ticker IN (SELECT unnest(?))
              AND isfinite(close) AND isfinite(sma20) AND isfinite(sma50) AND isfinite(sma200)
              AND least(close, sma20, sma50, sma200) > 0
        """, [day, tickers]).fetchall() if tickers else []
        count = len(rows)
        short = sum(close > sma20 for close, sma20, _, _ in rows)
        medium = sum(close > sma50 > sma200 for close, _, sma50, sma200 in rows)
        long = sum(close > sma20 > sma50 > sma200 for close, sma20, sma50, sma200 in rows)
        horizon, reason = None, "Cobertura insuficiente en el último cierre diario completo."
        if count >= minimum:
            if long / count >= 0.7:
                horizon, reason = "long", "Predomina la tendencia alcista en las tres medias."
            elif medium / count >= 0.6:
                horizon, reason = "medium", "Predomina la tendencia alcista en las medias de 50 y 200 sesiones."
            elif short / count >= 0.6:
                horizon, reason = "short", "Hay impulso reciente con menor confirmación de las medias largas."
            else:
                reason = "La tendencia alcista no predomina. Esperar es una opción."
        result[group] = {"day": day, "count": count, "universe": len(tickers), "above_20": short,
                         "medium": medium, "long": long, "horizon": horizon, "reason": reason,
                         "has_coverage": count >= minimum}
    return result


def selection_history(conn):
    binding = conn.execute("SELECT rearm_note FROM bot_state WHERE mode = ?", [MODE]).fetchone()
    if not binding or not binding[0]:
        return None, []
    rows = conn.execute("""
        SELECT revision, selected_at, stock_horizon, crypto_horizon
        FROM toshi_demo_horizon_history WHERE binding = ? ORDER BY revision DESC
    """, [binding[0]]).fetchall()
    return binding[0], rows


def save_selection(binding, revision, stock_horizon, crypto_horizon):
    if any(horizon is not None and horizon not in HORIZONS for horizon in (stock_horizon, crypto_horizon)):
        raise ValueError("El horizonte elegido no está disponible.")
    with transaction() as conn:
        current_binding, rows = selection_history(conn)
        if current_binding is None or binding != current_binding:
            raise ValueError("La cuenta Demo activa ha cambiado. Recarga el panel.")
        if revision != (rows[0][0] if rows else 0):
            raise ValueError("Hay una elección más reciente. Recarga el panel.")
        conn.execute("INSERT INTO toshi_demo_horizon_history VALUES (?, ?, ?, ?, ?)",
                     [binding, revision + 1, utcnow(), stock_horizon, crypto_horizon])
