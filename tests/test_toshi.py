"""Ciclo simulado sobre el almacén migrado y el proveedor existente."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from stocks_tracker.core import db
from stocks_tracker.core.config import project_root
from stocks_tracker.providers import yfinance_provider as yahoo
from stocks_tracker.toshi import engine

NOW = datetime(2026, 12, 4, 12)
BTC = "BTC-USD"


@pytest.fixture
def warehouse(tmp_path, monkeypatch):
    path = tmp_path / "tracker.duckdb"
    monkeypatch.setattr(db, "get_settings", lambda: SimpleNamespace(warehouse_path=path))
    db.migrate()
    return path


def cycle(minutes, price, *, bar_minutes=None):
    now = NOW + timedelta(minutes=minutes)
    bar = NOW + timedelta(minutes=minutes if bar_minutes is None else bar_minutes)
    quotes = pd.DataFrame([{
        "ticker": BTC, "source": "yfinance", "price": price,
        "bar_closed_at": bar.replace(tzinfo=UTC),
    }])
    return engine.run_cycle(quotes, now=now)


def test_lifecycle_reopens_database_between_cycles_and_deducts_costs(warehouse):
    assert cycle(0, 100) == "DISABLED"
    engine.set_state("RUNNING")
    cycle(0, 100)
    cycle(5, 101)
    cycle(5, 101)
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT status FROM orders").fetchall() == [("queued",)]
        assert conn.execute("SELECT count(*) FROM fills").fetchone() == (0,)

    cycle(10, 102)
    cycle(15, 98)
    cycle(20, 97)
    cycle(20, 97)
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT side, status FROM orders ORDER BY filled_at").fetchall() == [
            ("buy", "filled"), ("sell", "filled"),
        ]
        assert conn.execute("SELECT count(*) FROM bot_positions").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM fills").fetchone() == (2,)
        gross_exit = engine.NOTIONAL / 102 * 97
        assert engine.cash_balance(conn) == pytest.approx(
            engine.INITIAL_CASH - engine.NOTIONAL + gross_exit
            - (engine.NOTIONAL + gross_exit) * engine.FEE_RATE
        )
        assert conn.execute("""
            SELECT reason_code FROM decision_log WHERE decision = 'CLOSE'
        """).fetchall() == [("stop_loss",)]


def test_stale_future_and_repeated_bars_never_create_orders(warehouse):
    engine.set_state("RUNNING")
    cycle(0, 100)
    cycle(10, 110, bar_minutes=4)
    cycle(11, 120, bar_minutes=12)
    cycle(12, 200, bar_minutes=0)
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT closed_at, price FROM toshi_last_bar").fetchall() == [(NOW, 100)]
        assert conn.execute("SELECT count(*) FROM orders").fetchone() == (0,)


def test_pending_order_expires_without_a_fresh_following_bar(warehouse):
    engine.set_state("RUNNING")
    cycle(0, 100)
    cycle(5, 110)
    cycle(10, 110, bar_minutes=5)
    cycle(16, 110, bar_minutes=5)
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT status FROM orders").fetchall() == [("expired",)]
        assert conn.execute("SELECT count(*) FROM fills").fetchone() == (0,)


def test_dashboard_emergency_stop_cancels_queue_and_survives_restart(warehouse):
    engine.set_state("RUNNING")
    cycle(0, 100)
    cycle(5, 110)
    page = AppTest.from_file(str(project_root() / "src/stocks_tracker/app/pages/16_toshi.py")).run()
    assert not page.exception
    next(button for button in page.button if button.label == "Parada de emergencia").click().run()
    assert not page.exception
    assert next(metric for metric in page.metric if metric.label == "Estado").value == "Parada de emergencia"
    assert cycle(10, 120) == "HALTED"
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT status FROM orders").fetchall() == [("cancelled",)]
        assert conn.execute("SELECT count(*) FROM fills").fetchone() == (0,)


def test_yahoo_quote_keeps_arrival_and_completed_bar_times_distinct(monkeypatch):
    periods = pd.date_range(NOW - timedelta(minutes=1), periods=2, freq="min", tz="UTC")
    raw = pd.DataFrame({"Close": [100.0, 120.0]}, index=periods)
    monkeypatch.setattr(yahoo, "_import_yfinance", lambda: SimpleNamespace(download=lambda **_: raw))
    monkeypatch.setattr(yahoo, "utcnow", lambda: pd.Timestamp(NOW + timedelta(seconds=30)))

    provider = yahoo.YFinanceProvider()
    formal = provider.fetch_quotes([BTC], closed_only=True).iloc[0]
    latest = provider.fetch_quotes([BTC]).iloc[0]
    assert formal.price == 100
    assert formal.bar_closed_at == periods[1]
    assert latest.price == 120
    assert latest.bar_closed_at == periods[1] + timedelta(minutes=1)
    assert latest.as_of == formal.as_of
