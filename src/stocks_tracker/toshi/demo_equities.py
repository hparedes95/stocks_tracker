"""Selección y señales diarias a partir de Stocks Tracker."""

import math
from datetime import timedelta

from ..core.config import get_settings
from ..core.scoring import preset_hash
from ..core.trading_calendar import calendar_name, session_status, sessions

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


def short_term_stock_ranking(conn, now, *, ranking=None):
    """Rank the full US stock universe by five completed sessions of momentum."""
    if ranking is None:
        ranking = ranked_equities(conn, now, stocks_only=True)
    if not ranking:
        return {}
    _, day = next(iter(ranking.values()))
    dates = sessions(MARKET, day - timedelta(days=21), day)
    previous = dates[-6].date()
    rows = conn.execute("""
        SELECT d.ticker, current_price.adj_close / previous_price.adj_close - 1 AS momentum
        FROM indicators_daily d
        JOIN prices_daily current_price ON current_price.ticker = d.ticker AND current_price.date = d.date
        JOIN prices_daily previous_price ON previous_price.ticker = d.ticker AND previous_price.date = ?
        WHERE d.date = ? AND d.ticker IN (SELECT unnest(?))
          AND isfinite(d.close) AND isfinite(d.sma50) AND isfinite(d.sma200)
          AND d.close > d.sma50 AND d.sma50 > d.sma200 AND d.sma200 > 0
          AND isfinite(current_price.adj_close) AND isfinite(previous_price.adj_close)
          AND current_price.adj_close > previous_price.adj_close AND previous_price.adj_close > 0
    """, [previous, day, list(ranking)]).fetchall()
    rows.sort(key=lambda row: (-row[1], -ranking[row[0]][0], row[0]))
    return {ticker: (momentum, day) for ticker, momentum in rows}


def scan_stock_rotation(ranking, broker, *, universe=None):
    """Verify cash products in batches and retain the highest ranked eligible stocks."""
    symbols = list(universe if universe is not None else ranking)
    exclusions = {}
    candidates = []
    for offset in range(0, len(symbols), 100):
        batch = symbols[offset:offset + 100]
        eligible = broker.eligible_cash_instruments(batch, exclusions=exclusions)
        if eligible is None:
            return None
        for ticker in batch:
            product = eligible.get(ticker)
            if product is None:
                continue
            stop_min, stop_max = product.min_stop_loss_pct, product.max_stop_loss_pct
            target_min, target_max = product.min_take_profit_pct, product.max_take_profit_pct
            bounds = (stop_min, stop_max, target_min, target_max)
            if any(value is None or not math.isfinite(value) for value in bounds) or not (
                0 <= stop_min <= 3 <= stop_max and 0 <= target_min <= 5 <= target_max
            ):
                exclusions[ticker] = "protection_outside_range"
                continue
            candidate = {"ticker": ticker, **product.model_dump()}
            if ticker in ranking:
                score, day = ranking[ticker]
                candidate.update(momentum_5_sessions_pct=score * 100, ranking_date=day.isoformat())
            candidates.append(candidate)
    by_ticker = {candidate["ticker"]: candidate for candidate in candidates}
    watchlist = [by_ticker[ticker] for ticker in ranking if ticker in by_ticker][:WATCH_COUNT]
    return {"checked": len(symbols), "eligible": len(candidates),
            "watchlist": watchlist, "candidates": candidates, "excluded_symbols": exclusions}
