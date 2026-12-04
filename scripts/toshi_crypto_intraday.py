"""Publish an observation-only intraday heartbeat from the existing provider."""
import math
from datetime import datetime, timezone

import pandas as pd

from stocks_tracker.backtest.toshi import publish, report_path
from stocks_tracker.providers.yfinance_provider import YFinanceProvider

TICKERS = ["BTC-USD", "ETH-USD"]


def observe(quotes, now):
    rows = []
    for ticker in TICKERS:
        selected = quotes[quotes.ticker == ticker]
        stamp, price = None, None
        if len(selected) == 1:
            row = selected.iloc[0]
            bar = pd.Timestamp(row.get("bar_closed_at"))
            if pd.notna(bar) and bar.tzinfo is not None and row.source == "yfinance":
                age = (now - bar).total_seconds()
                if 0 <= age <= 300 and math.isfinite(row.price) and row.price > 0:
                    stamp, price = bar.isoformat(), float(row.price)
        rows.append({"ticker": ticker, "bar_close": stamp, "price": price,
                     "quality": "fresh" if stamp else "unavailable",
                     "decision": "abstención", "execution": "disabled"})
    return {"mode": "intraday-observation-only", "checked_at": now.isoformat(), "observations": rows}


def main():
    empty = pd.DataFrame(columns=["ticker"])
    try:
        quotes = YFinanceProvider().fetch_quotes(TICKERS, closed_only=True)
    except Exception:
        publish(observe(empty, datetime.now(timezone.utc)), report_path().with_name("crypto-intraday.json"))
        raise
    publish(observe(quotes, datetime.now(timezone.utc)), report_path().with_name("crypto-intraday.json"))


if __name__ == "__main__":
    main()
