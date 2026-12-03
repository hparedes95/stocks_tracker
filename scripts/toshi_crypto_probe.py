"""Read-only BTC/ETH research from a restored Stocks Tracker snapshot."""
import argparse
import hashlib
from pathlib import Path

import duckdb
import pandas as pd

from stocks_tracker.backtest.toshi import publish, report_path
from stocks_tracker.core.config import get_settings
from stocks_tracker.core.holding_analysis import _market, _opinion, _technical
from stocks_tracker.core.quality import evaluar


def inspect(conn, cutoff):
    results = []
    for ticker in ("BTC-USD", "ETH-USD"):
        prices = conn.execute(
            "SELECT * FROM prices_daily WHERE ticker=? AND date<=? ORDER BY date",
            [ticker, cutoff.date()],
        ).fetchdf()
        window = _market(conn, ticker, cutoff)
        metrics, reason = _technical(window, cutoff)
        issues = evaluar(prices, instrumentos_ohlc={ticker}, hoy=cutoff.date()) if not prices.empty else []
        last = window.date.iloc[-1].date() if not window.empty else None
        if last != cutoff.date():
            reason = "Falta el último cierre diario UTC completo."
        if any(issue.bloquea for issue in issues):
            reason = "Controles de calidad bloqueantes."
        opinion, reasons = _opinion(metrics) if metrics and not reason else ("Sin señal", [reason])
        results.append({
            "signal_id": hashlib.sha256(f"crypto-research-v1:{ticker}:{cutoff.date()}".encode()).hexdigest(),
            "ticker": ticker, "last_close": last.isoformat() if last else None,
            "quality": [f"{i.check}: {i.severity}" for i in issues], "observations": len(prices),
            "research": opinion, "reasons": reasons, "decision": "abstención",
            "decision_reason": "Análisis diario de investigación; no es una señal de ejecución.",
        })
    return {"mode": "crypto-research-no-orders", "cutoff": str(cutoff.date()), "signals": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    snapshot = args.snapshot.resolve(strict=True)
    warehouse = get_settings().warehouse_path
    if warehouse.exists() and snapshot.samefile(warehouse):
        parser.error("Se requiere una copia aislada")
    cutoff = pd.Timestamp.now(tz="UTC").tz_localize(None).normalize() - pd.Timedelta(days=1)
    with duckdb.connect(str(snapshot), read_only=True) as conn:
        result = inspect(conn, cutoff)
    output = report_path().with_name("crypto-research.json")
    publish(result, output)
    print(output)


if __name__ == "__main__":
    main()
