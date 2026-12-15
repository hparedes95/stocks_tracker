"""Selección y señales diarias a partir de Stocks Tracker."""

import math

from ..core.config import get_settings
from ..core.scoring import preset_hash
from ..core.trading_calendar import calendar_name, session_status

MARKET = "XNYS"
WATCH_COUNT = 8


def ranked_equities(conn, now, *, stocks_only=False):
    _, day = session_status(MARKET, now)
    weights = preset_hash(str(get_settings().compute.get("weights_preset", "balanced")))
    rows = conn.execute("""
        SELECT i.ticker, i.country, i.exchange, f.composite, f.date
        FROM factor_scores f
        JOIN scoring_runs r USING (date, weights_hash)
        JOIN instruments i USING (ticker)
        JOIN indicators_daily d ON d.ticker = f.ticker AND d.date = f.date
        JOIN prices_daily p ON p.ticker = f.ticker AND p.date = f.date
        WHERE f.date = ? AND f.weights_hash = ? AND i.is_active AND i.currency = 'USD'
          AND (i.asset_class = 'equity' OR (NOT ? AND i.asset_class = 'etf')) AND isfinite(f.composite)
          AND isfinite(d.close) AND d.close > 0 AND p.volume > 0
        ORDER BY f.composite DESC, i.ticker
    """, [day, weights, stocks_only]).fetchall()
    return {ticker: (score, ranked_on) for ticker, country, exchange, score, ranked_on in rows
            if calendar_name(country, exchange) == MARKET}


def daily_stock_signal(conn, ticker, session, ask, target_pct):
    """Margen bruto hasta el objetivo anclado al cierre, condicionado a la tendencia."""
    row = conn.execute("""
        SELECT d.close, d.sma50, d.sma200
        FROM indicators_daily d JOIN instruments i USING (ticker)
        WHERE d.ticker = ? AND d.date = ? AND i.asset_class = 'equity'
    """, [ticker, session]).fetchone()
    if row is None or any(value is None or not math.isfinite(value) or value <= 0 for value in row):
        return None, "daily_indicators_unavailable"
    close, medium, long = row
    if not close > medium > long:
        return None, "no_daily_signal"
    headroom = close * (1 + target_pct / 100) / ask - 1
    if headroom <= 0:
        return None, "no_daily_upside"
    return headroom, "positive_daily_trend"
