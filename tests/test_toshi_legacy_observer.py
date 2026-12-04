from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from scripts.toshi_crypto_intraday import observe


@pytest.mark.parametrize("age,quality", [(None, "unavailable"), (301, "unavailable"), (60, "fresh")])
def test_observation_uses_close_not_receipt(age, quality):
    now = datetime(2026, 12, 4, tzinfo=UTC)
    row = dict(ticker="BTC-USD", as_of=now, price=50000, source="yfinance")
    if age is not None:
        row["bar_closed_at"] = now - timedelta(seconds=age)
    result = observe(pd.DataFrame([row]), now)["observations"][0]
    assert result["quality"] == quality
    assert result["decision"] == "abstención"
    assert result["execution"] == "disabled"


def test_only_one_operational_toshi_menu_entry():
    from pathlib import Path
    from stocks_tracker.core.config import project_root

    menu = (Path(project_root()) / "src/stocks_tracker/app/main.py").read_text()
    assert menu.count('title="Toshi"') == 1
    assert 'title="Toshi Demo"' not in menu
    assert '"Investigación": [' in menu
    assert 'title="Investigación BTC/ETH y replay"' in menu
