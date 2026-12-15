"""Ejecuta un ciclo de Toshi desde un programador externo a Streamlit."""

import pandas as pd

from ..core.db import arrancar, connect
from ..core.observability import emit
from ..providers.base import ProviderError
from ..providers.yfinance_provider import YFinanceProvider
from .engine import TICKERS, get_state, run_cycle


def main() -> None:
    with connect(read_only=True) as db:
        if get_state(db) != "RUNNING":
            return
    try:
        quotes = YFinanceProvider().fetch_quotes(list(TICKERS), closed_only=True)
    except ProviderError as exc:
        emit("toshi.quotes_failed", level="warning", error=type(exc).__name__)
        quotes = pd.DataFrame()
    state = run_cycle(quotes)
    emit("toshi.cycle", state=state)


if __name__ == "__main__":
    arrancar(main)
