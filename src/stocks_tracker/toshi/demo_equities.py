"""Selección de acciones y ETF a partir del ranking diario de Stocks Tracker."""

from ..core.config import get_settings
from ..core.scoring import preset_hash
from ..core.trading_calendar import calendar_name, session_status

MARKET = "XNYS"
WATCH_COUNT = 8


def ranked_equities(conn, now):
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
          AND i.asset_class IN ('equity', 'etf') AND isfinite(f.composite)
          AND isfinite(d.close) AND d.close > 0 AND p.volume > 0
        ORDER BY f.composite DESC, i.ticker
    """, [day, weights]).fetchall()
    return {ticker: (score, ranked_on) for ticker, country, exchange, score, ranked_on in rows
            if calendar_name(country, exchange) == MARKET}
