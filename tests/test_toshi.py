"""Ciclo simulado sobre el almacén migrado y el proveedor existente."""

from __future__ import annotations

import json
import sys
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest
import requests
from streamlit.testing.v1 import AppTest

from stocks_tracker.core import db
from stocks_tracker.core.config import project_root
from stocks_tracker.core.scoring import preset_hash
from stocks_tracker.providers import yfinance_provider as yahoo
from stocks_tracker.toshi import (
    demo_cycle,
    demo_dispatch,
    demo_equities,
    demo_lookup,
    demo_market,
    demo_risk,
    engine,
    run_demo,
)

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


def test_simulation_emergency_stop_cancels_queue_and_survives_restart(warehouse):
    engine.set_state("RUNNING")
    cycle(0, 100)
    cycle(5, 110)
    engine.set_state("HALTED")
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


@pytest.mark.parametrize("reply", ["accepted", "timeout", "wrong_reference", "redirect"])
def test_demo_dispatch_claims_before_request_and_never_resends(warehouse, monkeypatch, reply):
    monkeypatch.setattr(demo_dispatch, "utcnow", lambda: NOW)
    gateway = demo_dispatch.OpenClawDemo("https://gateway.example", "fixture")
    order = demo_dispatch.Buy(instrument_id=123, usd=10, stop_loss=95, take_profit=105)
    later = NOW + timedelta(minutes=5)
    reference = demo_dispatch.enqueue("signal-one", order, expires_at=later)
    assert demo_dispatch.enqueue("signal-one", order, expires_at=later) == reference
    with pytest.raises(ValueError, match="otro contenido"):
        demo_dispatch.enqueue("signal-one", order, expires_at=later + timedelta(minutes=1))
    other = demo_dispatch.enqueue("signal-two", order, expires_at=later)

    def send(url, *, json: dict, allow_redirects, **_):
        assert url == "https://gateway.example/toshi/demo/orders"
        assert not allow_redirects
        assert json["reference_id"] == str(reference)
        assert json["account"] == "demo"
        assert json["expires_at"] == "2026-12-04T12:05:00+00:00"
        with db.connect(read_only=True) as conn:
            assert conn.execute(
                "SELECT status FROM orders WHERE client_order_id = ?", [str(reference)],
            ).fetchone() == ("claimed",)
        calls.append(url)
        if reply == "timeout":
            raise requests.Timeout
        return SimpleNamespace(
            status_code=307 if reply == "redirect" else 202,
            content=encode_receipt(reference if reply != "wrong_reference" else other),
        )

    def encode_receipt(ref):
        return json.dumps({
            "account": "demo", "reference_id": str(ref), "broker_order_id": 42,
        }).encode()

    calls = []
    monkeypatch.setattr(demo_dispatch.requests, "post", send)
    assert demo_dispatch.dispatch(reference, gateway) == "blocked"
    assert not calls
    with db.connect() as conn:
        conn.execute("INSERT INTO bot_state (mode, state) VALUES (?, 'RUNNING')",
                     [demo_dispatch.MODE])

    expected = "acknowledged" if reply == "accepted" else "uncertain"
    assert demo_dispatch.dispatch(reference, gateway) == expected
    assert demo_dispatch.dispatch(reference, gateway) == "not_queued"
    assert demo_dispatch.dispatch(other, gateway) == "blocked"
    assert len(calls) == 1
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT count(*) FROM fills").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM bot_positions").fetchone() == (0,)


def test_demo_order_expires_before_dispatch(warehouse, monkeypatch):
    monkeypatch.setattr(demo_dispatch, "utcnow", lambda: NOW)
    order = demo_dispatch.Close(instrument_id=123, position_id=10, units=0.005)
    reference = demo_dispatch.enqueue("close-position", order, expires_at=NOW + timedelta(seconds=1))
    monkeypatch.setattr(demo_dispatch, "utcnow", lambda: NOW + timedelta(seconds=1))
    gateway = demo_dispatch.OpenClawDemo("https://gateway.example", "fixture")
    assert demo_dispatch.dispatch(reference, gateway) == "expired"


@pytest.mark.parametrize("kind", ["open", "close"])
def test_demo_reconciliation_persists_only_a_complete_fill_once(warehouse, monkeypatch, kind):
    monkeypatch.setattr(demo_dispatch, "utcnow", lambda: NOW)
    monkeypatch.setattr(demo_lookup, "utcnow", lambda: NOW + timedelta(minutes=2))
    order = (
        demo_dispatch.Buy(instrument_id=123, usd=10, stop_loss=95, take_profit=105)
        if kind == "open" else demo_dispatch.Close(instrument_id=123, position_id=10, units=0.1)
    )
    reference = demo_dispatch.enqueue("lookup-fixture", order, expires_at=NOW + timedelta(minutes=5))
    with db.connect() as conn:
        conn.execute("UPDATE orders SET status = 'claimed', submitted_at = ? WHERE client_order_id = ?",
                     [NOW, str(reference)])

    lookup = demo_lookup.EtoroDemoLookup("fixture-app", "fixture-user", account_id=1234, customer_id=44)
    stamp = "2026-12-04T12:01:00Z"
    expected_path = (
        "/api/v2/trading/info/demo/orders:lookup"
        if kind == "open" else "/api/v1/trading/info/demo/close-orders/42"
    )
    report = {
        "accountId": 1234, "orderId": 42, "status": {"id": 3},
        "action": "open", "transaction": "buy", "requestedAmount": 10,
        "asset": {"instrumentId": 123, "leverage": 1, "side": "long"},
        "positionExecutions": [{"positionId": 10, "openingData": {
            "orderId": 42, "executionTime": stamp, "units": 0.1, "avgPrice": 100,
        }}],
    } if kind == "open" else {
        "CID": 44, "orderID": 42, "statusID": 3, "instrumentID": 123,
        "positions": [{"positionID": 10, "occurred": stamp, "units": 0.1, "rate": 101}],
    }

    def get(url, *, params, allow_redirects, **_):
        assert url == "https://public-api.etoro.com" + expected_path
        assert allow_redirects is False
        assert params == ({"referenceId": str(reference)} if kind == "open" else None)
        return SimpleNamespace(status_code=200, content=json.dumps(report).encode())

    monkeypatch.setattr(demo_lookup.requests, "get", get)
    if kind == "close":
        assert lookup.inspect(reference) is None  # No broker ID to look up.
        with db.connect() as conn:
            conn.execute("UPDATE orders SET broker_order_id = '42' WHERE client_order_id = ?",
                         [str(reference)])
    result = lookup.inspect(reference)
    assert result is not None
    assert (result.broker_order_id, result.position_id, result.units) == (42, 10, 0.1)
    if kind == "open":
        report["status"]["id"] = 5
    else:
        report["positions"][0]["units"] = 0.01
    assert not lookup.reconcile(reference)
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT status FROM orders").fetchall() == [("claimed",)]
        assert conn.execute("SELECT count(*) FROM fills").fetchone() == (0,)

    if kind == "open":
        report["status"]["id"] = 3
    else:
        report["positions"][0]["units"] = 0.1
    assert lookup.reconcile(reference)
    assert not lookup.reconcile(reference)
    assert demo_dispatch.enqueue("lookup-fixture", order, expires_at=NOW + timedelta(minutes=5)) == reference
    with db.connect(read_only=True) as conn:
        saved, = conn.execute("SELECT status, broker_order_id, raw FROM orders").fetchall()
        assert saved[:2] == ("filled", "42")
        assert json.loads(saved[2])["verified_fill"]["position_id"] == 10
        assert conn.execute("SELECT qty, commission FROM fills").fetchall() == [(0.1, None)]


@pytest.mark.parametrize("block", [None, "cash", "budget", "foreign", "portfolio", "stale", "stale_recovered",
    "slow_quotes", "stop", "daily_loss", "drawdown", "position", "trade_risk", "daily_loss_headroom",
])
def test_demo_automatic_cycle_with_reconciliation(warehouse, tmp_path, monkeypatch, block):
    clock = SimpleNamespace(now=NOW, price=100, sent=[], present=False, confirm=False,
                            quote_reads=0, portfolio_reads=0, elapsed=0)
    events = []
    waits = []

    def wait(seconds):
        waits.append(seconds)
        clock.elapsed += seconds

    monkeypatch.setattr(demo_cycle, "emit", lambda event, **data: events.append((event, data)))
    monkeypatch.setattr(demo_cycle, "sleep", wait)
    monkeypatch.setattr(demo_cycle, "monotonic", lambda: clock.elapsed)
    for module in (demo_cycle, demo_dispatch, demo_lookup):
        monkeypatch.setattr(module, "utcnow", lambda: clock.now)

    instruments = {BTC: 101, "ETH-USD": 202}
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments=instruments, order_usd=10,
        cost_reserve_usd=1, daily_budget_usd=11, total_budget_usd=22,
        experimental_capital_usd=1000, max_position_pct=1 if block == "position" else 10,
        max_risk_per_trade_pct=1 if block == "trade_risk" else 5,
        max_daily_loss_pct=10 if block == "drawdown" else 2,
        max_drawdown_pct=2 if block == "drawdown" else 10,
        stop_file=tmp_path / "STOP",
    )
    demo_cycle.set_state("RUNNING", policy=policy)
    if block == "budget":
        old = demo_dispatch.Buy(instrument_id=101, usd=10, stop_loss=95, take_profit=105)
        ref = demo_dispatch.enqueue("previous-admission", old, expires_at=NOW + timedelta(minutes=5),
                                    cost_reserve_usd=1)
        with db.connect() as conn:
            conn.execute("UPDATE orders SET status = 'rejected', submitted_at = ? WHERE client_order_id = ?",
                         [NOW, str(ref)])
    broker = demo_market.EtoroDemoMarket("fixture-app", "fixture-user", account_id=1234, customer_id=44)
    gateway = demo_dispatch.OpenClawDemo("https://gateway.example", "fixture")

    def get(url, *, params=None, **_):
        if url.startswith("https://gateway.example"):
            data = {"account": "demo", "binding": "fixture-pair", "max_usd": 10, "write_enabled": True,
                    "instruments": {"101": "real", "202": "real"}}
        elif url.endswith("/demo/pnl"):
            clock.portfolio_reads += 1
            if block == "portfolio":
                return SimpleNamespace(status_code=503)
            positions = []
            if clock.present:
                positions = [{"positionID": 10, "instrumentID": 101, "units": 0.1,
                             "amount": 10, "unrealizedPnL": {"pnL": clock.price * 0.1 - 10}}]
            if block == "foreign":
                positions.append({"positionID": 99, "instrumentID": 101, "units": 0.1})
            credit = 1 if block == "cash" else 1000
            if clock.now > NOW:
                credit = {"daily_loss": 950, "drawdown": 950, "daily_loss_headroom": 985}.get(block, credit)
            data = {"clientPortfolio": {"credit": credit, "positions": positions,
                                        "orders": [], "ordersForOpen": [], "ordersForClose": []}}
        elif url.endswith("/market-data/rates"):
            assert params == {"instrumentIds": "101,202"}
            clock.quote_reads += 1
            if block == "slow_quotes":
                clock.elapsed += 20
            sample = (clock.quote_reads - 1) % 6
            stale = block in {"stale", "slow_quotes"} or (block == "stale_recovered" and sample < 5)
            stamp = clock.now - timedelta(seconds=74 + 10 * sample) if stale else clock.now
            data = {"results": [
                {"instrumentId": index, "quoteType": "realtime", "date": stamp.replace(tzinfo=UTC).isoformat(),
                 "bid": clock.price, "ask": clock.price} for index in (101, 202)
            ]}
        elif url.endswith("/demo/orders:lookup"):
            assert params == {"referenceId": clock.sent[0]["reference_id"]}
            if not clock.confirm:
                return SimpleNamespace(status_code=404)
            data = {
                "accountId": 1234, "orderId": 42, "status": {"id": 3},
                "action": "open", "transaction": "buy", "requestedAmount": 10,
                "asset": {"instrumentId": 101, "leverage": 1, "side": "long"},
                "positionExecutions": [{"positionId": 10, "openingData": {
                    "orderId": 42, "executionTime": "2026-12-04T12:05:01Z", "units": 0.1, "avgPrice": 101,
                }}],
            }
        else:
            assert url.endswith("/demo/close-orders/43")
            data = {"CID": 44, "orderID": 43, "statusID": 3, "instrumentID": 101,
                    "positions": [{"positionID": 10, "occurred": "2026-12-04T12:15:01Z",
                                   "units": 0.1, "rate": 97}]}
        return SimpleNamespace(status_code=200, json=lambda: data, content=json.dumps(data).encode())

    def send(url, *, json: dict, **_):
        assert url == "https://gateway.example/toshi/demo/orders"
        clock.sent.append(json)
        if json["action"] == "BUY":
            raise requests.Timeout
        assert json["action"] == "CLOSE"
        assert json["position_id"] == 10
        assert json["units"] == 0.1
        data = {"account": "demo", "reference_id": json["reference_id"], "broker_order_id": 43}
        return SimpleNamespace(status_code=202, content=encode(data))

    def encode(data):
        return json.dumps(data).encode()

    def candles(tickers, *, closed_only):
        assert tickers == list(instruments)
        assert closed_only
        return pd.DataFrame([
            {"ticker": BTC, "source": "yfinance", "price": clock.price,
             "bar_closed_at": clock.now.replace(tzinfo=UTC)}
        ])

    def runner():
        return demo_cycle.DemoCycle(policy, gateway, broker, binding="fixture-pair",
                                    provider=SimpleNamespace(fetch_quotes=candles))

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(requests, "post", send)
    assert runner().run() == {
        "foreign": "position_mismatch", "portfolio": "broker_data_unavailable", "stale": "broker_data_unavailable",
        "slow_quotes": "broker_data_unavailable",
    }.get(block, "hold")
    if block in {"stale", "stale_recovered"}:
        assert clock.quote_reads == 6
        assert waits == [10] * 5
        event, data = events[-1]
        assert "74.0 s" in data["initial_quotes"][BTC]
        assert "74.0 s" in data["initial_quotes"]["ETH-USD"]
        assert len(data["quote_attempts"]) == 6
        assert "94.0 s" in data["quote_attempts"][2]["problems"][BTC]
        if block == "stale":
            assert event == "toshi.demo_broker_data_unavailable"
            assert data["reason"] == "quotes"
            assert "124.0 s" in data["retry_quotes"][BTC]
            problem = runner().preflight_problem()
            assert "BTC-USD" in problem and "ETH-USD" in problem and "74.0 s" in problem
        else:
            assert event == "toshi.demo_quotes_recovered"
            assert not data["quote_attempts"][-1]["problems"]
            assert clock.portfolio_reads == 2
    elif block == "slow_quotes":
        assert clock.quote_reads == 3
        assert waits == [10, 10]
        assert len(events[-1][1]["quote_attempts"]) == 3
    elif block == "portfolio":
        assert not waits and clock.quote_reads == 0
        assert events == [("toshi.demo_broker_data_unavailable", {"level": "warning", "reason": "portfolio"})]
    else:
        assert not waits and clock.quote_reads == 1
    clock.now += timedelta(minutes=5)
    clock.price = 101
    if block == "stop":
        policy.stop_file.touch()
    if block not in {None, "stale_recovered"}:
        assert runner().run() == {
            "cash": "hold", "budget": "hold", "foreign": "position_mismatch",
            "stale": "broker_data_unavailable", "portfolio": "broker_data_unavailable", "stop": "stopped",
            "slow_quotes": "broker_data_unavailable",
            "daily_loss": "hold", "drawdown": "hold", "position": "hold", "trade_risk": "hold",
            "daily_loss_headroom": "hold",
        }[block]
        assert not clock.sent
        if block in {"daily_loss", "drawdown", "position", "trade_risk", "daily_loss_headroom"}:
            expected_reason = block if block == "daily_loss_headroom" else block + "_limit"
            with db.connect(read_only=True) as conn:
                assert conn.execute(
                    "SELECT reason_code FROM decision_log WHERE ticker = ? ORDER BY logged_at DESC LIMIT 1",
                    [BTC],
                ).fetchone() == (expected_reason,)
        return

    assert runner().run() == "uncertain"
    clock.now += timedelta(minutes=5)
    assert runner().run() == "awaiting_reconciliation"
    assert len(clock.sent) == 1
    clock.confirm = clock.present = True
    assert runner().run() == "reconciled"
    clock.now += timedelta(minutes=5)
    clock.price = 97
    assert runner().run() == "acknowledged"
    clock.now += timedelta(minutes=5)
    clock.present = False
    demo_cycle.set_state("HALTED")
    assert runner().run() == "reconciled"
    assert runner().run() == "stopped"
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT side, ticker FROM fills ORDER BY filled_at").fetchall() == [
            ("buy", BTC), ("sell", BTC),
        ]


def test_dashboard_halts_demo_and_retains_uncertain_dispatch(warehouse, tmp_path, monkeypatch):
    monkeypatch.setattr(demo_dispatch, "utcnow", lambda: NOW)
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202},
        order_usd=10, cost_reserve_usd=1, daily_budget_usd=11, total_budget_usd=22,
        experimental_capital_usd=1000, max_position_pct=10, max_risk_per_trade_pct=5,
        max_daily_loss_pct=2, max_drawdown_pct=10, stop_file=tmp_path / "STOP",
    )
    demo_cycle.set_state("RUNNING", policy=policy)
    order = demo_dispatch.Buy(instrument_id=101, usd=10, stop_loss=95, take_profit=105)
    expires = NOW + timedelta(minutes=5)
    claimed = demo_dispatch.enqueue("already_sent", order, expires_at=expires)
    demo_dispatch.enqueue("unsent", order, expires_at=expires)
    with db.connect() as conn:
        conn.execute("UPDATE orders SET status = 'claimed' WHERE client_order_id = ?", [str(claimed)])
    page = AppTest.from_file(str(project_root() / "src/stocks_tracker/app/pages/16_toshi.py")).run()
    next(button for button in page.button if button.label == "Parada de emergencia Demo").click().run()
    assert not page.exception
    with db.connect(read_only=True) as conn:
        assert engine.get_state(conn) == "DISABLED"
        assert conn.execute("SELECT state FROM bot_state WHERE mode = ?",
                            [demo_dispatch.MODE]).fetchone() == ("HALTED",)
        assert conn.execute("SELECT status FROM orders ORDER BY intent_id").fetchall() == [
            ("claimed",), ("cancelled",),
        ]


@pytest.mark.parametrize("claimed_close", [False, True])
def test_demo_recovers_opening_and_history_close_once(warehouse, tmp_path, monkeypatch, claimed_close):
    for module in (demo_cycle, demo_dispatch, demo_lookup):
        monkeypatch.setattr(module, "utcnow", lambda: NOW + timedelta(hours=2))
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202}, order_usd=10,
        cost_reserve_usd=1, experimental_capital_usd=1000, max_position_pct=10, max_risk_per_trade_pct=5,
        max_daily_loss_pct=3, max_drawdown_pct=10, stop_file=tmp_path / "STOP",
    )
    demo_cycle.set_state("RUNNING", policy=policy)
    order = demo_dispatch.Buy(instrument_id=101, usd=10, stop_loss=95, take_profit=105)
    reference = demo_dispatch.enqueue("broker-stop-sample", order, ticker=BTC, expires_at=NOW + timedelta(hours=3))
    with db.connect() as conn:
        conn.execute("UPDATE orders SET status='acknowledged', broker_order_id='42', submitted_at=? "
                     "WHERE client_order_id=?", [NOW, str(reference)])
    portfolio = {"clientPortfolio": {"credit": 1005, "positions": [], "orders": [], "ordersForOpen": [],
                                    "ordersForClose": []}}
    reports = [{"positionId": 10, "instrumentId": 101, "orderId": 42, "isBuy": True, "units": 0.1,
                "openRate": 100, "closeRate": 105, "closeTimestamp": "2026-12-04T13:00:00Z"}]
    lookups = []
    reported_amount = 10.01

    def get(url, *, params=None, **_):
        if url.endswith("/orders:lookup"):
            lookups.append(params)
            if params == {"referenceId": str(reference)}:
                return SimpleNamespace(status_code=404)
            assert params == {"orderId": 42}
            data = {"accountId": 1234, "orderId": 42, "status": {"id": 3}, "action": "open",
                    "transaction": "buy", "requestedAmount": reported_amount,
                    "asset": {"instrumentId": 101, "leverage": 1, "side": "long"},
                    "positionExecutions": [{"positionId": 10, "openingData": {
                        "orderId": 42, "executionTime": "2026-12-04T12:01:00Z", "units": 0.1, "avgPrice": 100,
                    }}]}
        elif url.endswith("/trade/history"):
            assert params == {"minDate": "2026-12-04T00:00:00Z", "page": 1, "pageSize": 100}
            data = reports
        elif url.endswith("/demo/pnl"):
            data = portfolio
        else:
            assert url.endswith("/market-data/rates")
            data = {"results": [{"instrumentId": instrument, "quoteType": "realtime",
                                 "date": "2026-12-04T14:00:00Z", "bid": 105, "ask": 105}
                                for instrument in (101, 202)]}
        return SimpleNamespace(status_code=200, content=json.dumps(data).encode())

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(requests, "post", lambda *_a, **_kw: pytest.fail("No se debe reenviar ninguna orden"))
    runner = demo_cycle.DemoCycle(policy, SimpleNamespace(readiness_problem=lambda *_a, **_kw: None),
                                  demo_market.EtoroDemoMarket("app", "user", account_id=1234, customer_id=44),
                                  binding="fixture", provider=SimpleNamespace(fetch_quotes=lambda *_a, **_kw: pd.DataFrame()))
    assert runner.run() == "awaiting_reconciliation"
    reported_amount = 9.94
    assert runner.run() == "awaiting_reconciliation"
    reported_amount = 9.96
    assert runner.run() == "reconciled"
    assert lookups == [{"orderId": 42}] * 3
    if claimed_close:
        reference = demo_dispatch.enqueue(
            "close-without-receipt", demo_dispatch.Close(instrument_id=101, position_id=10, units=0.1),
            expires_at=NOW + timedelta(hours=3),
        )
        with db.connect() as conn:
            conn.execute("""
                UPDATE orders SET status = 'claimed', submitted_at = ? WHERE client_order_id = ?
            """, [NOW + timedelta(minutes=30), str(reference)])
    reports[0]["units"] = 0.05
    assert runner.run() == ("awaiting_reconciliation" if claimed_close else "position_mismatch")
    if claimed_close:
        reports[0]["closeTimestamp"] = "2026-12-04T12:15:00Z"
        reports[0]["units"] = 0.1
        assert runner.run() == "awaiting_reconciliation"
        reports[0]["closeTimestamp"] = "2026-12-04T13:00:00Z"
    reports[0]["units"] = 0.1
    assert runner.run() == "reconciled"
    assert runner.run() == "hold"
    with db.connect(read_only=True) as conn:
        assert demo_cycle._owned(conn) == []
        assert conn.execute("SELECT side, broker_order_id, price FROM fills ORDER BY filled_at").fetchall() == [
            ("buy", "42", 100.0), ("sell", None, 105.0),
        ]
        assert conn.execute("SELECT DISTINCT status FROM orders").fetchall() == [("filled",)]


def test_dashboard_shows_demo_decisions_and_distinguishes_confirmed_orders(warehouse):
    with db.connect() as conn:
        conn.execute("""
            INSERT INTO portfolio_snapshots (snapshot_at, mode, cash, equity)
            VALUES (?, ?, 900, 1000)
        """, [NOW, demo_dispatch.MODE])
        conn.executemany("""
            INSERT INTO bot_positions (ticker, mode, qty, avg_entry_price)
            VALUES (?, ?, 1, 100)
        """, [(BTC, demo_dispatch.MODE), ("ETH-USD", engine.MODE)])
        conn.executemany("""
            INSERT INTO decision_log (decision_id, run_id, logged_at, mode, ticker, decision, reason_code)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, [
            ("demo", "cycle-demo", NOW, demo_dispatch.MODE, BTC, "HOLD", "no_signal"),
            ("simulation", "cycle-simulation", NOW, engine.MODE, "ETH-USD", "BUY", "positive_momentum"),
        ])
        conn.executemany("""
            INSERT INTO orders (client_order_id, mode, ticker, side, status, raw, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, [
            ("demo-filled", demo_dispatch.MODE, BTC, "buy", "filled", '{"order":{"action":"BUY"}}', NOW),
            ("demo-pending", demo_dispatch.MODE, BTC, "sell", "acknowledged", '{"order":{"action":"CLOSE"}}',
             NOW + timedelta(seconds=1)),
            ("simulation", engine.MODE, "ETH-USD", "buy", "filled", None, NOW),
        ])

    page = AppTest.from_file(str(project_root() / "src/stocks_tracker/app/pages/16_toshi.py")).run()
    assert not page.exception
    assert not any("simulaci" in item.label.lower() for item in page.button)
    assert [tab.label for tab in page.tabs] == ["Posiciones abiertas", "Órdenes Demo", "Decisiones Demo", "Riesgo Demo", "Horizonte Demo"]
    assert page.tabs[0].dataframe[0].value["Activo"].tolist() == [BTC]
    assert any("Última lectura de eToro · 2026-12-04 12:00:00 UTC" in caption.value
               for caption in page.caption)
    assert any("Última evaluación · 2026-12-04 12:00:00 UTC" in caption.value for caption in page.caption)
    decisions = next(tab for tab in page.tabs if tab.label == "Decisiones Demo").dataframe[0].value
    assert decisions[["Activo", "Decisión", "Motivo"]].to_dict("records") == [
        {"Activo": BTC, "Decisión": "HOLD", "Motivo": "no_signal"},
    ]
    orders = next(tab for tab in page.tabs if tab.label == "Órdenes Demo").dataframe[0].value
    assert list(orders[["Activo", "Operación", "Estado"]].itertuples(index=False, name=None)) == [
        (BTC, "Cerrar posición", "Recibida por eToro"), (BTC, "Abrir largo", "Confirmada por eToro"),
    ]


def test_dashboard_reads_broker_positions_even_with_empty_journal(warehouse, monkeypatch):
    from stocks_tracker.toshi.demo_market import EtoroDemoMarket

    monkeypatch.setenv("TOSHI_ETORO_APP_KEY", "demo-app-fixture")
    monkeypatch.setenv("TOSHI_ETORO_USER_KEY", "demo-user-fixture")
    monkeypatch.setattr(demo_cycle, "configured_policy", lambda: SimpleNamespace(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202},
    ))
    portfolio = SimpleNamespace(positions=[
        SimpleNamespace(positionID=1, instrumentID=101, units=0.02),
        SimpleNamespace(positionID=2, instrumentID=202, units=0.7, isBuy=False),
    ])
    monkeypatch.setattr(EtoroDemoMarket, "portfolio", lambda self: portfolio)
    page = AppTest.from_file(str(project_root() / "src/stocks_tracker/app/pages/16_toshi.py")).run()
    next(button for button in page.button if button.label == "Consultar cartera de eToro Demo").click().run()
    assert not page.exception
    rows = page.tabs[0].dataframe[0].value
    assert rows["Activo"].tolist() == [BTC, "ETH-USD"]
    assert rows["Unidades"].tolist() == [0.02, 0.7]
    assert rows["Lado"].tolist() == ["—", "Corto"]
    assert any("El diario local registra cero" in caption.value for caption in page.caption)


def test_local_gateway_bypasses_proxy_and_rejects_nonlocal_cleartext(monkeypatch):
    gateway = demo_dispatch.OpenClawDemo("http://127.0.0.1:18789", "fixture")
    with pytest.raises(ValueError):
        demo_dispatch.OpenClawDemo("http://gateway.example:18789", "fixture")

    snapshot = {"account": "demo", "binding": "fixture-pair", "max_usd": 10, "write_enabled": True,
                "instruments": {"101": "real"}}

    def get(session, url, **options):
        assert not session.trust_env
        assert url == "http://127.0.0.1:18789/toshi/demo/orders"
        assert not options["allow_redirects"]
        return SimpleNamespace(status_code=200, json=lambda: snapshot)

    monkeypatch.setattr(requests.Session, "get", get)
    assert gateway.ready("fixture-pair", {101}, 10)
    assert not gateway.ready("another-pair", {101}, 10)
    assert not gateway.ready("fixture-pair", {101}, 11)
    snapshot["write_enabled"] = False
    assert gateway.readiness_problem("fixture-pair", {101}, 10) is None
    assert not gateway.ready("fixture-pair", {101}, 10)
    snapshot["max_usd"] = None
    assert gateway.readiness_problem() is None
    assert "tope Demo" in gateway.readiness_problem("fixture-pair", {101}, 10)


@pytest.mark.parametrize("configured", [False, True])
def test_demo_preflight_reports_safe_configuration_locations(tmp_path, monkeypatch, capsys, configured):
    variables = ("TOSHI_DEMO_POLICY", "TOSHI_DEMO_GATEWAY_SECRET", "TOSHI_ETORO_APP_KEY", "TOSHI_ETORO_USER_KEY")
    for name in variables:
        monkeypatch.delenv(name, raising=False)

    def unexpected(*_args, **_kwargs):
        pytest.fail("la prevalidación de configuración abrió el almacén o consultó la red")

    monkeypatch.setattr(run_demo.db, "connect", unexpected)
    monkeypatch.setattr(requests, "get", unexpected)
    monkeypatch.setattr(sys, "argv", ["run_demo", "--check"])
    if configured:
        policy = tmp_path / "policy.json"
        policy.write_text(json.dumps({
            "account_id": 1234, "customer_id": 44, "instruments": {BTC: 101, "ETH-USD": 202},
            "order_usd": 10, "stop_file": str(tmp_path / "STOP"),
            "private-unexpected-field": "private-fixture-value",
        }), encoding="utf-8")
        monkeypatch.setenv(variables[0], str(policy))
        for name in variables[1:]:
            monkeypatch.setenv(name, "private-fixture-value")

    assert run_demo.main() == 1
    log = capsys.readouterr().err
    expected = ("cost_reserve_usd", "experimental_capital_usd", "max_daily_loss_pct") if configured else variables
    assert all(name in log for name in expected)
    assert "daily_budget_usd" not in log and "total_budget_usd" not in log
    assert "private-fixture-value" not in log
    assert "private-unexpected-field" not in log


def test_demo_gateway_check_works_without_policy_or_broker_access(monkeypatch, capsys):
    monkeypatch.delenv("TOSHI_DEMO_POLICY", raising=False)
    monkeypatch.delenv("TOSHI_ETORO_APP_KEY", raising=False)
    monkeypatch.delenv("TOSHI_ETORO_USER_KEY", raising=False)
    monkeypatch.setenv("TOSHI_DEMO_GATEWAY_URL", "https://gateway.example")
    monkeypatch.setenv("TOSHI_DEMO_GATEWAY_SECRET", "fixture")
    monkeypatch.setattr(sys, "argv", ["run_demo", "--check-gateway"])

    def unexpected(*_args, **_kwargs):
        pytest.fail("--check-gateway must not write or access DuckDB")

    monkeypatch.setattr(run_demo.db, "connect", unexpected)
    monkeypatch.setattr(requests, "post", unexpected)

    def get(url, **_):
        assert url == "https://gateway.example/toshi/demo/orders"
        return SimpleNamespace(status_code=404, content=b"private-error-body")

    monkeypatch.setattr(requests, "get", get)
    assert run_demo.main() == 1
    log = capsys.readouterr().err
    assert "OpenClaw devolvió HTTP 404" in log
    assert "private-error-body" not in log


def test_demo_enable_rejects_a_read_only_gateway(warehouse, tmp_path, monkeypatch, capsys):
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202},
        order_usd=10, cost_reserve_usd=1, daily_budget_usd=11, total_budget_usd=22,
        experimental_capital_usd=1000, max_position_pct=10, max_risk_per_trade_pct=5,
        max_daily_loss_pct=2, max_drawdown_pct=10, stop_file=tmp_path / "STOP",
    )
    gateway = demo_dispatch.OpenClawDemo("https://gateway.example", "fixture")
    preflight = {"account": "demo", "binding": "fixture-pair", "max_usd": 10, "write_enabled": False,
                 "instruments": {"101": "real", "202": "real"}}
    monkeypatch.setattr(requests, "get", lambda *_args, **_kwargs:
                        SimpleNamespace(status_code=200, json=lambda: preflight))
    runner = demo_cycle.DemoCycle(policy, gateway, None, binding="fixture-pair")
    monkeypatch.setattr(run_demo, "configured_cycle", lambda: runner)
    monkeypatch.setattr(run_demo, "_cycle_lock", nullcontext)
    monkeypatch.setattr(sys, "argv", ["run_demo", "--enable"])
    assert run_demo.main() == 1
    assert "modo de solo lectura" in capsys.readouterr().err
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT state FROM bot_state WHERE mode = ?",
                            [demo_dispatch.MODE]).fetchone() is None


@pytest.mark.parametrize("permanent", [False, True])
def test_demo_loss_limits_latch_and_use_the_last_observation_at_midnight(warehouse, tmp_path, permanent):
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202},
        order_usd=10, cost_reserve_usd=1, daily_budget_usd=11, total_budget_usd=22,
        experimental_capital_usd=1000, max_position_pct=10, max_risk_per_trade_pct=5,
        max_daily_loss_pct=2, max_drawdown_pct=2 if permanent else 10,
        stop_file=tmp_path / "STOP",
    )
    demo_cycle.set_state("RUNNING", policy=policy)

    def evaluate(cash, now):
        portfolio = demo_market.Portfolio(credit=cash, positions=[], orders=[],
                                          ordersForOpen=[], ordersForClose=[])
        cycle = demo_cycle.DemoCycle(policy, None, None, binding="fixture")
        with demo_cycle.transaction() as conn:
            return cycle._loss_room(conn, portfolio, now)[0]

    before_midnight = NOW.replace(hour=23, minute=55)
    assert evaluate(100_000, before_midnight) is None
    rule = "drawdown_limit" if permanent else "daily_loss_limit"
    reduced = 99_000 if permanent else 99_970
    assert evaluate(reduced, before_midnight + timedelta(minutes=5)) == rule
    assert evaluate(100_000, before_midnight + timedelta(minutes=10)) == rule
    demo_cycle.set_state("RUNNING", policy=policy)
    assert evaluate(100_000, before_midnight + timedelta(days=1, minutes=5)) == (
        "drawdown_limit" if permanent else None
    )
    with db.connect(read_only=True) as conn:
        assert conn.execute("""
            SELECT equity, pnl_day, drawdown_pct FROM portfolio_snapshots
            WHERE mode = ? ORDER BY snapshot_at LIMIT 2
        """, [demo_dispatch.MODE]).fetchall() == [
            (100_000, 0, 0), (reduced, reduced - 100_000, (100_000 - reduced) / 10),
        ]


def test_demo_equity_uses_broker_investment_and_unrealized_pnl():
    position = {"positionID": 42, "instrumentID": 101, "units": 0.2, "amount": 25,
                "unrealizedPnL": {"pnL": -3}}
    portfolio = demo_market.Portfolio(credit=100, positions=[position], orders=[],
                                      ordersForOpen=[], ordersForClose=[])
    assert portfolio.equity == 122
    portfolio.positions[0].unrealizedPnL = None
    assert portfolio.equity is None


@pytest.mark.parametrize("case", ["no_position", "open_position", "protective_close", "dynamic_position"])
def test_demo_chooses_the_strongest_after_spread_even_after_repeated_buys(
    warehouse, tmp_path, case,
):
    existing_position = case != "no_position"
    instruments = {BTC: 101, "ETH-USD": 202}
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments=instruments,
        order_usd=None if case == "dynamic_position" else 10, min_order_usd=10, cost_reserve_usd=1,
        experimental_capital_usd=1000, max_position_pct=10, max_risk_per_trade_pct=5,
        max_daily_loss_pct=3, max_drawdown_pct=10,
        stop_file=tmp_path / "STOP",
    )
    demo_cycle.set_state("RUNNING", policy=policy)
    rows = []
    for i in range(5):
        order_id, position_id = f"history-{i}", i + 30
        evidence = json.dumps({
            "order": {"instrument_id": 101, "usd": 10},
            "verified_fill": {"position_id": position_id},
            "cost_reserve_usd": 1,
        })
        rows.append((f"buy-{order_id}", demo_dispatch.MODE, BTC, "buy", NOW, evidence))
        if i < 4 or not existing_position:
            rows.append((f"close-{order_id}", demo_dispatch.MODE, BTC, "sell", NOW, evidence))
    with db.connect() as conn:
        conn.executemany("""
            INSERT INTO orders (client_order_id, mode, ticker, side, submitted_at, raw, status,
                                filled_qty, filled_avg_price)
            VALUES (?, ?, ?, ?, ?, ?, 'filled', 0.1, 100)
        """, rows)
        conn.executemany("INSERT INTO toshi_demo_last_bar VALUES (?, ?, 100)", [
            (ticker, NOW - timedelta(minutes=5)) for ticker in instruments
        ])

    portfolio = demo_market.Portfolio(
        credit=990 if existing_position else 1000, orders=[], ordersForOpen=[], ordersForClose=[],
        positions=[{"positionID": 34, "instrumentID": 101, "units": 0.1,
                    "amount": 10, "unrealizedPnL": {"pnL": 0}}] if existing_position else [],
    )
    runner = demo_cycle.DemoCycle(policy, None, None, binding="fixture")
    btc_price = 96 if case == "protective_close" else 101
    bars = pd.DataFrame([
        {"ticker": ticker, "source": "yfinance", "price": price, "bar_closed_at": NOW.replace(tzinfo=UTC)}
        for ticker, price in ((BTC, btc_price), ("ETH-USD", 101.2))
    ])
    quotes = {
        101: demo_market.Quote(instrumentId=101, quoteType="realtime", date=NOW,
                               bid=btc_price - 0.9, ask=btc_price),
        202: demo_market.Quote(instrumentId=202, quoteType="realtime", date=NOW, bid=101.2, ask=101.2),
    }

    result = runner._evaluate(bars, portfolio, quotes, NOW)
    expected = [(BTC, "CLOSE"), ("ETH-USD", "HOLD")] if case == "protective_close" else [
        (BTC, "HOLD"), ("ETH-USD", "BUY"),
    ]
    assert (result[0], result[2].action) == next(row for row in expected if row[1] != "HOLD")
    if case == "dynamic_position":
        assert result[2].usd == 18
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT ticker, decision FROM decision_log ORDER BY ticker").fetchall() == expected


def test_demo_defers_a_buy_if_the_spread_consumes_the_observed_move(warehouse, tmp_path):
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202},
        order_usd=10, cost_reserve_usd=1, experimental_capital_usd=1000,
        max_position_pct=10, max_risk_per_trade_pct=5, max_daily_loss_pct=3, max_drawdown_pct=10,
        stop_file=tmp_path / "STOP",
    )
    demo_cycle.set_state("RUNNING", policy=policy)
    runner = demo_cycle.DemoCycle(policy, None, None, binding="fixture")
    portfolio = demo_market.Portfolio(credit=1000, positions=[], orders=[], ordersForOpen=[], ordersForClose=[])
    with db.connect() as conn:
        conn.execute("INSERT INTO toshi_demo_last_bar VALUES (?, ?, 100)", [BTC, NOW - timedelta(minutes=5)])
    bars = pd.DataFrame([{
        "ticker": BTC, "source": "yfinance", "price": 100.6, "bar_closed_at": NOW.replace(tzinfo=UTC),
    }])
    quotes = {
        instrument: demo_market.Quote(instrumentId=instrument, quoteType="realtime",
                                      date=NOW, bid=100, ask=101)
        for instrument in (101, 202)
    }
    assert runner._evaluate(bars, portfolio, quotes, NOW) == "hold"
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT reason_code FROM decision_log WHERE ticker = ?", [BTC]).fetchone() == (
            "spread_exceeds_signal",
        )


@pytest.mark.parametrize("action", ["BUY", "SELL"])
def test_demo_selects_net_cost_leverage_and_reconciles_both_directions(warehouse, tmp_path, monkeypatch, action):
    short = action == "SELL"
    clock = SimpleNamespace(now=NOW, price=100, position=False)
    for module in (demo_cycle, demo_dispatch, demo_lookup):
        monkeypatch.setattr(module, "utcnow", lambda: clock.now)
    options = [
        {"action": action, "settlement": "cfd", "leverage": leverage, "minimum_margin_usd": 10,
         "minimum_exposure_usd": 10, "stop_loss_pct": 3, "take_profit_pct": 5,
         "roundtrip_cost_pct": cost, "roundtrip_cost_usd": 0}
        for leverage, cost in ((1, 0.8), (2, 0.1))
    ]
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202}, trade_options={BTC: options},
        min_order_usd=10, cost_reserve_usd=1, capital_basis="demo_equity", max_position_pct=10,
        max_risk_per_trade_pct=5, max_daily_loss_pct=10, max_drawdown_pct=10, stop_file=tmp_path / "STOP",
    )
    assert policy.gateway_products == {"101": {action: {"cfd": [1, 2]}}}
    demo_cycle.set_state("RUNNING", policy=policy)
    sent = []

    def get(url, *, params=None, **_):
        if url.startswith("https://gateway.example"):
            data = {"account": "demo", "binding": "fixture", "max_usd": None, "write_enabled": True,
                    "max_risk_pct": 5, "cost_reserve_usd": 1, "cost_reserve_pct": 0,
                    "instruments": {"101": "real", "202": "real"}, "products": policy.gateway_products}
        elif url.endswith("/demo/pnl"):
            positions = [{"positionId": 10, "instrumentId": 101, "units": 0.49,
                          "amount": 24.5, "unrealizedPnL": {"pnL": 0},
                          "isBuy": not short, "leverage": 2}] if clock.position else []
            data = {"clientPortfolio": {"credit": 975.5 if positions else 1000, "positions": positions,
                                        "orders": [], "ordersForOpen": [], "ordersForClose": []}}
        elif url.endswith("/market-data/rates"):
            data = {"results": [{"instrumentId": instrument, "quoteType": "realtime",
                                 "date": clock.now.isoformat() + "Z", "bid": clock.price, "ask": clock.price}
                                for instrument in (101, 202)]}
        elif url.endswith("/demo/orders:lookup"):
            assert params == {"orderId": 42}
            data = {"accountId": 1234, "orderId": 42, "status": {"id": 3}, "action": "open",
                    "transaction": "sellShort" if short else "buy", "requestedAmount": 24.5,
                    "asset": {"instrumentId": 101, "leverage": 2, "side": "short" if short else "long",
                              "settlementType": "cfd"}, "positionExecutions": [{"positionId": 10, "openingData": {
                                  "orderId": 42, "executionTime": "2026-12-04T12:05:01Z",
                                  "units": 0.49, "avgPrice": 99 if short else 101,
                              }}]}
        else:
            assert url.endswith("/demo/close-orders/43")
            data = {"CID": 44, "orderID": 43, "statusID": 3, "instrumentID": 101,
                    "positions": [{"positionID": 10, "occurred": "2026-12-04T12:15:01Z",
                                   "units": 0.49, "rate": clock.price}]}
        return SimpleNamespace(status_code=200, json=lambda: data, content=json.dumps(data).encode())

    def post(url, *, json: dict, **_):
        assert url == "https://gateway.example/toshi/demo/orders"
        sent.append(json)
        receipt = {"account": "demo", "reference_id": json["reference_id"], "broker_order_id": 41 + len(sent)}
        return SimpleNamespace(status_code=202, content=encode(receipt))

    def encode(data):
        return json.dumps(data).encode()

    def candles(_tickers, *, closed_only):
        assert closed_only
        return pd.DataFrame([{"ticker": BTC, "source": "yfinance", "price": clock.price,
                              "bar_closed_at": clock.now.replace(tzinfo=UTC)}])

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(requests, "post", post)
    gateway = demo_dispatch.OpenClawDemo("https://gateway.example", "fixture")
    broker = demo_market.EtoroDemoMarket("fixture-app", "fixture-user", account_id=1234, customer_id=44)
    runner = demo_cycle.DemoCycle(policy, gateway, broker, binding="fixture",
                                  provider=SimpleNamespace(fetch_quotes=candles))
    assert runner.run() == "hold"
    clock.now += timedelta(minutes=5)
    clock.price = 99 if short else 101
    assert runner.run() == "acknowledged"
    opening, = sent
    assert (opening["action"], opening["usd"], opening["leverage"]) == (action, 24.5, 2)
    clock.now += timedelta(minutes=5)
    clock.position = True
    assert runner.run() == "reconciled"
    clock.now += timedelta(minutes=5)
    clock.price = 100.5 if short else 99.5
    assert runner.run() == "acknowledged"
    closing = sent[-1]
    assert (closing["action"], closing["position_id"], closing["units"]) == ("CLOSE", 10, 0.49)
    assert closing.get("position_side") == ("short" if short else None)
    clock.now += timedelta(minutes=5)
    clock.position = False
    assert runner.run() == "reconciled"
    with db.connect(read_only=True) as conn:
        assert demo_cycle._owned(conn) == []
        assert conn.execute("SELECT side FROM fills ORDER BY filled_at").fetchall() == (
            [("sell",), ("buy",)] if short else [("buy",), ("sell",)]
        )


@pytest.mark.parametrize(("quantity_type", "accepted"), [("all", True), ("amountOnly", True), ("unitsOnly", False)])
def test_equity_eligibility_queries_demo_without_dispatch(monkeypatch, quantity_type, accepted):
    def eligibility(url, *, json, **_):
        assert url == "https://public-api.etoro.com/api/v2/trading/info/demo/eligibility"
        assert json == {"symbols": ["ACME", "FUND", "OTHER"], "currency": "USD"}
        base = {"allowOpenPosition": True, "allowClosePosition": True,
                "allowedOrderQuantityType": quantity_type, "minPositionExposure": 10}
        product = {"direction": "LONG", "settlementType": "REAL", "leverageValues": [1],
                   "isPotential": False, "allowStopLossTakeProfit": True, "minPositionAmount": 10}
        return SimpleNamespace(status_code=200, json=lambda: {
            "currency": "usd", "eligibilities": [
                dict(base, instrumentId=303, symbol="ACME", leverageConfigs=[product]),
                dict(base, instrumentId=404, symbol="FUND",
                     leverageConfigs=[dict(product, settlementType="CFD")]),
            ],
        })

    monkeypatch.setattr(requests, "post", eligibility)
    broker = demo_market.EtoroDemoMarket("app", "user", account_id=1234, customer_id=44)
    exclusions = {}
    result = broker.eligible_cash_instruments(["ACME", "FUND", "OTHER"], exclusions=exclusions)
    assert set(result) == ({"ACME"} if accepted else set())
    assert exclusions["FUND"] == "no_cash_long_x1"
    assert exclusions["OTHER"] == "not_returned"
    if accepted:
        assert result["ACME"].instrument_id == 303
    else:
        assert exclusions["ACME"] == "amount_entry_unverified"


def test_demo_quote_parser_keeps_valid_assets_when_other_quotes_are_invalid(monkeypatch):
    def get(_url, **_):
        quote = {"instrumentId": 101, "quoteType": "realtime", "date": "2026-12-04T12:00:00Z",
                 "bid": 100, "ask": 101}
        data = {"results": [quote, {"instrumentId": 202}, dict(quote, instrumentId=303),
                            dict(quote, instrumentId=303), dict(quote, instrumentId=404)]}
        return SimpleNamespace(status_code=200, content=json.dumps(data).encode())

    monkeypatch.setattr(requests, "get", get)
    broker = demo_market.EtoroDemoMarket("app", "user", account_id=1234, customer_id=44)
    assert set(broker.quotes({101, 202, 303})) == {101}


@pytest.mark.parametrize("commission", [0.0, 3.0])
def test_ranked_equity_trades_during_regular_hours_even_when_eth_has_no_quote(warehouse, tmp_path, monkeypatch, commission):
    ticker = "ACME"
    now = datetime(2026, 12, 7, 15, 0)
    clock = SimpleNamespace(now=now, price=101)
    for module in (demo_cycle, demo_dispatch, demo_lookup):
        monkeypatch.setattr(module, "utcnow", lambda: clock.now)
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202, ticker: 303},
        trade_options={ticker: [{"action": "BUY", "settlement": "real", "leverage": 1,
                                 "minimum_margin_usd": 10, "minimum_exposure_usd": 10,
                                 "stop_loss_pct": 3, "take_profit_pct": 5,
                                 "roundtrip_cost_pct": 0.1, "roundtrip_cost_usd": commission}]},
        min_order_usd=10, cost_reserve_usd=1, capital_basis="demo_equity", max_position_pct=10,
        max_risk_per_trade_pct=5, max_daily_loss_pct=10, max_drawdown_pct=10, stop_file=tmp_path / "STOP",
    )
    demo_cycle.set_state("RUNNING", policy=policy)
    with db.connect() as conn:
        inputs = [(ticker, "equity", "USD", 1.5), ("FUND", "etf", "USD", 2.0), ("FOREIGN", "equity", "EUR", 3.0)]
        weights = preset_hash(str(demo_equities.get_settings().compute.get("weights_preset", "balanced")))
        conn.execute("INSERT INTO scoring_runs (date, weights_hash) VALUES ('2026-12-04', ?)", [weights])
        for symbol, asset_class, currency, score in inputs:
            conn.execute("INSERT INTO instruments (ticker, asset_class, currency, exchange) VALUES (?, ?, ?, 'NYSE')",
                         [symbol, asset_class, currency])
            conn.execute("INSERT INTO prices_daily (ticker, date, volume) VALUES (?, '2026-12-04', 1000)", [symbol])
            conn.execute("INSERT INTO indicators_daily (ticker, date, close, sma50, sma200) "
                         "VALUES (?, '2026-12-04', 100, 95, 90)", [symbol])
            conn.execute("INSERT INTO factor_scores (ticker, date, weights_hash, composite) "
                         "VALUES (?, '2026-12-04', ?, ?)", [symbol, weights, score])
        assert list(demo_equities.ranked_equities(conn, now)) == ["FUND", ticker]

    portfolio = demo_market.Portfolio(credit=1000, positions=[], orders=[], ordersForOpen=[], ordersForClose=[])
    subscriptions = []

    def rates(ids):
        subscriptions.append(ids)
        return {instrument: demo_market.Quote(instrumentId=instrument, quoteType="realtime", date=clock.now,
                                              bid=clock.price, ask=clock.price) for instrument in ids if instrument != 202}

    def candles(tickers, *, closed_only):
        assert closed_only
        return pd.DataFrame([{"ticker": symbol, "source": "yfinance",
                              "price": 101 if clock.now == now and symbol == ticker else 100,
                              "bar_closed_at": clock.now.replace(tzinfo=UTC)} for symbol in tickers])

    sent = []

    def submit(order, reference, *, expires_at):
        sent.append(order)
        return demo_dispatch.Acknowledgement(account="demo", reference_id=reference, broker_order_id=41 + len(sent))

    broker = demo_market.EtoroDemoMarket("fixture", "fixture", account_id=1234, customer_id=44)
    monkeypatch.setattr(broker, "portfolio", lambda: portfolio)
    monkeypatch.setattr(broker, "quotes", rates)
    runner = demo_cycle.DemoCycle(policy, SimpleNamespace(readiness_problem=lambda *_a, **_kw: None, submit=submit),
                                  broker, binding="fixture", provider=SimpleNamespace(fetch_quotes=candles))
    clock.now = now.replace(hour=13)
    assert runner.run() == "hold"
    assert subscriptions[-1] == {101, 202}
    clock.now = now
    assert runner.run() == ("hold" if commission else "acknowledged")
    if commission:
        assert sent == []
    else:
        opening, = sent
        assert opening.instrument_id == 303 and opening.action == "BUY" and opening.leverage == 1
    with db.connect(read_only=True) as conn:
        rows = conn.execute("SELECT ticker, decision, reason_code FROM decision_log WHERE logged_at = ?", [now])
        assert dict((symbol, (action, reason)) for symbol, action, reason in rows.fetchall()) == {
            BTC: ("HOLD", "no_signal"), "ETH-USD": ("HOLD", "broker_data_unavailable"),
            ticker: ("HOLD", "no_signal_after_costs") if commission else ("BUY", "positive_net_daily_signal"),
        }

    if commission:
        return

    def execution_stamp():
        return (clock.now - timedelta(minutes=4)).replace(tzinfo=UTC).isoformat()

    def report(path, *, params=None):
        if params == {"orderId": 42}:
            data = {
                "accountId": 1234, "orderId": 42, "status": {"id": 3}, "action": "open",
                "transaction": "buy", "requestedAmount": opening.usd,
                "asset": {"instrumentId": 303, "leverage": 1, "side": "long", "settlementType": "real"},
                "positionExecutions": [{"positionId": 10, "openingData": {
                    "orderId": 42, "executionTime": execution_stamp(), "units": 0.4, "avgPrice": 101,
                }}],
            }
        else:
            assert path.endswith("/demo/close-orders/43")
            data = {"CID": 44, "orderID": 43, "statusID": 3, "instrumentID": 303,
                    "positions": [{"positionID": 10, "occurred": execution_stamp(),
                                   "units": 0.4, "rate": 95}]}
        return json.dumps(data).encode()

    monkeypatch.setattr(broker, "_get", report)
    clock.now += timedelta(minutes=5)
    assert runner.run() == "reconciled"
    portfolio = demo_market.Portfolio(credit=1000 - opening.usd, orders=[], ordersForOpen=[], ordersForClose=[],
                                      positions=[{"positionID": 10, "instrumentID": 303, "units": 0.4,
                                                  "amount": opening.usd, "unrealizedPnL": {"pnL": 0},
                                                  "isBuy": True, "leverage": 1}])
    clock.now += timedelta(minutes=5)
    clock.price = 95
    assert runner.run() == "acknowledged"
    assert isinstance(sent[-1], demo_dispatch.Close)
    clock.now += timedelta(minutes=5)
    assert runner.run() == "reconciled"
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM fills WHERE ticker = ?", [ticker]).fetchone() == (2,)
        assert demo_cycle._owned(conn) == []


@pytest.mark.parametrize(("cash", "daily_room", "drawdown_room", "budget", "expected"), [
    (80_000, 300, 1500, float("inf"), (119, None)),
    (30.456, 300, 1500, float("inf"), (29.45, None)),
    (80_000, 30, 1500, float("inf"), (29, None)),
    (80_000, 300, 50, float("inf"), (48.99, None)),
    (80_000, 300, 1500, 25, (24, None)),
    (80_000, 10.99, 1500, float("inf"), (None, "daily_loss_headroom")),
])
def test_dynamic_demo_size_uses_remaining_risk_without_a_fixed_order_amount(
    tmp_path, cash, daily_room, drawdown_room, budget, expected,
):
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202},
        min_order_usd=10, cost_reserve_usd=1,
        experimental_capital_usd=6000, max_position_pct=12, max_risk_per_trade_pct=2,
        max_daily_loss_pct=4, max_drawdown_pct=20, stop_file=tmp_path / "STOP",
    )
    positions = [{"positionID": 3, "instrumentID": 101, "units": 1, "amount": 1000,
                  "unrealizedPnL": {"pnL": 0}}] if cash < 100 else []
    portfolio = demo_market.Portfolio(credit=cash, positions=positions, orders=[],
                                      ordersForOpen=[], ordersForClose=[])
    cycle = demo_cycle.DemoCycle(policy, None, None, binding="fixture")
    assert policy.gateway_cap_usd == 119
    assert cycle._size_buy(portfolio, daily_room, drawdown_room, budget) == expected


@pytest.mark.parametrize(("balance", "expected"), [(80_000, 1551.45), (20_000, 386.4)])
def test_demo_equity_mode_resizes_when_the_broker_balance_changes(warehouse, tmp_path, balance, expected):
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202},
        capital_basis="demo_equity", min_order_usd=10, cost_reserve_usd=2, cost_reserve_pct=3,
        max_position_pct=12, max_risk_per_trade_pct=2, max_daily_loss_pct=4, max_drawdown_pct=20,
        stop_file=tmp_path / "STOP",
    )
    assert policy.gateway_cap_usd is None
    demo_cycle.set_state("RUNNING", policy=policy)
    portfolio = demo_market.Portfolio(credit=balance, positions=[], orders=[], ordersForOpen=[], ordersForClose=[])
    cycle = demo_cycle.DemoCycle(policy, None, None, binding="fixture")
    with demo_cycle.transaction() as conn:
        rule, daily_room, drawdown_room = cycle._loss_room(conn, portfolio, NOW)
    assert rule is None
    assert daily_room == balance * 0.04
    assert drawdown_room == balance * 0.2
    assert cycle._size_buy(portfolio, daily_room, drawdown_room, float("inf")) == (expected, None)


def test_confirmed_gateway_risk_block_is_not_an_uncertain_dispatch(warehouse, monkeypatch):
    monkeypatch.setattr(demo_dispatch, "utcnow", lambda: NOW)
    gateway = demo_dispatch.OpenClawDemo("https://gateway.example", "fixture")
    order = demo_dispatch.Buy(instrument_id=123, usd=10, stop_loss=95, take_profit=105)
    reference = demo_dispatch.enqueue("blocked-risk", order, expires_at=NOW + timedelta(minutes=5))
    with db.connect() as conn:
        conn.execute("INSERT INTO bot_state (mode, state) VALUES (?, 'RUNNING')", [demo_dispatch.MODE])

    def send(*_args, **_kwargs):
        data = {"account": "demo", "reference_id": str(reference), "error": "account_risk_rejected"}
        return SimpleNamespace(status_code=409, content=json.dumps(data).encode())

    monkeypatch.setattr(requests, "post", send)
    assert demo_dispatch.dispatch(reference, gateway) == "gateway_risk_block"
    assert demo_dispatch.dispatch(reference, gateway) == "not_queued"
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT status, reject_reason FROM orders").fetchall() == [
            ("cancelled", "account_risk"),
        ]


def test_demo_assigned_capital_preserves_losses_and_blocks_stale_queue(warehouse, tmp_path, monkeypatch):
    monkeypatch.setattr(demo_dispatch, "utcnow", lambda: NOW)
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202},
        capital_basis="demo_equity", min_order_usd=10, cost_reserve_usd=1,
        max_position_pct=10, max_risk_per_trade_pct=1, max_daily_loss_pct=3,
        max_drawdown_pct=15, stop_file=tmp_path / "STOP",
    )
    demo_cycle.set_state("RUNNING", policy=policy)
    runner = demo_cycle.DemoCycle(policy, None, None, binding="fixture")
    portfolio = demo_market.Portfolio(credit=100_000, positions=[], orders=[],
                                      ordersForOpen=[], ordersForClose=[])
    assert runner._evaluate(pd.DataFrame(), portfolio, {}, NOW) == "hold"
    limits = demo_risk.Limits(capital_usd=5_000, max_position_pct=10, max_risk_per_trade_pct=1,
                              max_daily_loss_pct=3, max_drawdown_pct=15)
    order = demo_dispatch.Buy(instrument_id=101, usd=49, stop_loss=95, take_profit=105)
    expires = NOW + timedelta(minutes=5)
    early = demo_dispatch.enqueue("queued-before-change", order, expires_at=expires)
    assert demo_risk.save(limits, 0, policy.journal_binding) == 1
    with pytest.raises(ValueError, match="más reciente"):
        demo_risk.save(limits, 0, policy.journal_binding)
    with pytest.raises(ValueError, match="máximos"):
        demo_risk.save(limits.model_copy(update={"max_position_pct": 11}), 1, policy.journal_binding)
    late = demo_dispatch.enqueue("queued-after-change-by-old-cycle", order, expires_at=expires, risk_revision=0)
    gateway = SimpleNamespace(submit=lambda *_args, **_kwargs: pytest.fail("No enviar una entrada obsoleta"))
    assert demo_dispatch.dispatch(early, gateway) == "not_queued"
    assert demo_dispatch.dispatch(late, gateway) == "risk_policy_changed"

    with demo_cycle.transaction() as conn:
        assert demo_risk.read(conn)[2] == 0
        runner._loss_room(conn, portfolio, NOW + timedelta(minutes=1))
        revision, room, _ = demo_risk.limits_for_cycle(conn, policy, portfolio, NOW + timedelta(minutes=1))
        assert (revision, room) == (1, 50)
        assert demo_risk.read(conn)[4:7] == (5_000, 0, 5_000)

    holding = demo_market.Portfolio(
        credit=99_850, orders=[], ordersForOpen=[], ordersForClose=[],
        positions=[{"positionID": 3, "instrumentID": 101, "units": 1, "amount": 100,
                    "unrealizedPnL": {"pnL": 0}}],
    )
    assert demo_risk.save(limits.model_copy(update={"capital_usd": 100}), 1, policy.journal_binding) == 2
    with demo_cycle.transaction() as conn:
        stamp = NOW + timedelta(minutes=2)
        runner._loss_room(conn, holding, stamp)
        revision, room, _ = demo_risk.limits_for_cycle(conn, policy, holding, stamp)
        assert (revision, room) == (2, 0)
        assert demo_risk.read(conn)[4:7] == (50, 101, 0)

    page = AppTest.from_file(str(project_root() / "src/stocks_tracker/app/pages/16_toshi.py")).run()
    assert not page.exception
    assert next(item for item in page.metric if item.label == "Capital asignado").value == "100.00 USD"
    assert next(item for item in page.metric if item.label == "Resultado del ensayo").value == "-50.00 USD"


def test_demo_observes_gradual_momentum_without_sending_an_order(warehouse, tmp_path):
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202},
        capital_basis="demo_equity", min_order_usd=10, cost_reserve_usd=1,
        max_position_pct=10, max_risk_per_trade_pct=1, max_daily_loss_pct=3,
        max_drawdown_pct=15, stop_file=tmp_path / "STOP",
    )
    demo_cycle.set_state("RUNNING", policy=policy)
    runner = demo_cycle.DemoCycle(policy, None, None, binding="fixture")
    portfolio = demo_market.Portfolio(credit=100_000, positions=[], orders=[],
                                      ordersForOpen=[], ordersForClose=[])
    for minute in range(0, 31, 5):
        bar_time = NOW + timedelta(minutes=minute)
        price = 100 + minute * 0.025
        prices = pd.DataFrame([{
            "ticker": BTC, "source": "yfinance", "price": price,
            "bar_closed_at": bar_time.replace(tzinfo=UTC),
        }])
        rates = {
            instrument: demo_market.Quote(instrumentId=instrument, quoteType="realtime",
                                         date=bar_time.replace(tzinfo=UTC), bid=value, ask=value)
            for instrument, value in ((101, price), (202, 100))
        }
        assert runner._evaluate(prices, portfolio, rates, bar_time + timedelta(seconds=1)) == "hold"
    with db.connect(read_only=True) as conn:
        rows = conn.execute("""
            SELECT decision, reason_code, context FROM decision_log
            WHERE mode = ? AND ticker = ? ORDER BY logged_at
        """, [demo_dispatch.MODE, BTC]).fetchall()
        assert conn.execute("SELECT COUNT(*) FROM orders").fetchone() == (0,)
    first = json.loads(rows[0][2])["momentum_30m"]
    assert first["reason"] == "no_30m_reference"
    decision, reason, raw = rows[-1]
    assert (decision, reason) == ("HOLD", "no_signal")
    result = json.loads(raw)
    assert result["previous_bar"]["price"] == 100.625
    assert result["momentum_30m"]["signal"] == "BUY"
    assert result["momentum_30m"]["reference_closed_at"] == NOW.isoformat()
    assert result["momentum_30m"]["return_pct"] == pytest.approx(0.75)
    page = AppTest.from_file(str(project_root() / "src/stocks_tracker/app/pages/16_toshi.py")).run()
    assert not page.exception
    decisions = next(tab for tab in page.tabs if tab.label == "Decisiones Demo")
    assert decisions.dataframe[0].value.iloc[0]["Ensayo 30 min"] == "BUY"


def test_momentum_comparison_tracks_independent_positions_and_costs(warehouse):
    from stocks_tracker.toshi.compare_momentum import Trial, compare

    with db.connect() as conn:
        for index, (price, original, shadow) in enumerate((
            (100, 0.1, 0.8), (101, 0.9, 0.1), (107, 0.1, 0.1),
        )):
            stamp = NOW + timedelta(minutes=5 * index)
            context = {"bar_closed_at": stamp.isoformat(), "price": price, "bid": price, "ask": price,
                       "previous_bar": {"return_pct": original}, "momentum_30m": {"return_pct": shadow}}
            conn.execute("""
                INSERT INTO decision_log (decision_id, run_id, logged_at, mode, ticker, decision, context)
                VALUES (?, ?, ?, ?, ?, 'HOLD', ?)
            """, [str(index), str(index), stamp, demo_dispatch.MODE, BTC, json.dumps(context)])
    with db.connect(read_only=True) as conn:
        costs = Trial(commission_bps=100, slippage_bps=5)
        result = compare(conn, NOW, NOW + timedelta(minutes=15), costs)
        assert result == compare(conn, NOW, NOW + timedelta(minutes=15), costs)
        filtered = compare(conn, NOW, NOW + timedelta(minutes=15), costs, cost_filter=True)["strategies"]
        without_fees = compare(
            conn, NOW, NOW + timedelta(minutes=15), Trial(slippage_bps=5), cost_filter=True,
        )["strategies"]
        assert conn.execute("SELECT COUNT(*) FROM orders").fetchone() == (0,)
    assert result["cycles"] == result["observations_with_both_references"] == 3
    current = result["strategies"]["current"]
    shadow = result["strategies"]["momentum_30m"]
    assert current["closed_trades"] == shadow["closed_trades"] == 1
    assert shadow["trades"][0]["opened_at"] == NOW
    assert current["trades"][0]["opened_at"] == NOW + timedelta(minutes=5)
    assert shadow["trades"][0]["nominal_usd"] == 47.60
    assert shadow["trades"][0]["estimated_commission_usd"] > 0
    assert 0 < current["realized_net_usd"] < shadow["realized_net_usd"]
    assert shadow["max_observed_drawdown_pct"] > 0
    for name in ("current", "momentum_30m"):
        assert filtered[name] == result["strategies"][name]
        candidate = filtered[f"{name}_cost_filter"]
        assert candidate["candidates_below_cost"] == 1
        assert candidate["closed_trades"] == 0
        assert candidate["open_positions"] == []
        assert without_fees[f"{name}_cost_filter"]["closed_trades"] == 1


def test_demo_recovers_receipt_after_database_lock_without_resending(warehouse, tmp_path, monkeypatch):
    monkeypatch.setattr(demo_dispatch, "utcnow", lambda: NOW)
    monkeypatch.setattr(demo_lookup, "utcnow", lambda: NOW + timedelta(minutes=2))
    policy = demo_cycle.Policy(
        account_id=1234, customer_id=44, instruments={BTC: 101, "ETH-USD": 202},
        capital_basis="demo_equity", min_order_usd=10, cost_reserve_usd=1,
        max_position_pct=10, max_risk_per_trade_pct=1, max_daily_loss_pct=3,
        max_drawdown_pct=15, stop_file=tmp_path / "STOP",
    )
    demo_cycle.set_state("RUNNING", policy=policy)
    order = demo_dispatch.Buy(instrument_id=101, usd=10, stop_loss=95, take_profit=105)
    reference = demo_dispatch.enqueue("accepted-during-lock", order, expires_at=NOW + timedelta(minutes=5))
    receipt = {"account": "demo", "reference_id": str(reference), "broker_order_id": 42}
    posts = []

    def post(url, **kwargs):
        posts.append(kwargs["json"])
        return SimpleNamespace(status_code=202, content=json.dumps(receipt).encode())

    def get(url, *, params, **kwargs):
        if url.startswith("https://gateway.example"):
            assert params == {"reference_id": str(reference)}
            return SimpleNamespace(status_code=200, json=lambda: {"binding": "fixture", "receipt": receipt})
        assert params == {"orderId": 42}
        data = {"accountId": 1234, "orderId": 42, "status": {"id": 3},
                "action": "open", "transaction": "buy", "requestedAmount": 10,
                "asset": {"instrumentId": 101, "leverage": 1, "side": "long"},
                "positionExecutions": [{"positionId": 10, "openingData": {
                    "orderId": 42, "executionTime": "2026-12-04T12:01:00Z", "units": 0.1, "avgPrice": 100,
                }}]}
        return SimpleNamespace(status_code=200, content=json.dumps(data).encode())

    def busy(_receipt):
        raise db.AlmacenOcupado("bloqueo de ensayo")

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    with monkeypatch.context() as locked:
        locked.setattr(demo_dispatch, "persist_acknowledgement", busy)
        assert demo_dispatch.dispatch(
            reference, demo_dispatch.OpenClawDemo("https://gateway.example", "fixture"),
        ) == "uncertain"
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT status, broker_order_id FROM orders").fetchone() == ("claimed", None)

    gateway = demo_dispatch.OpenClawDemo("https://gateway.example", "fixture")
    broker = demo_market.EtoroDemoMarket("fixture-app", "fixture-user", account_id=1234, customer_id=44)
    assert demo_cycle.DemoCycle(policy, gateway, broker, binding="fixture").run() == "reconciled"
    assert demo_dispatch.dispatch(reference, gateway) == "not_queued"
    assert len(posts) == 1
    with db.connect(read_only=True) as conn:
        assert conn.execute("SELECT status, broker_order_id FROM orders").fetchone() == ("filled", "42")
        assert conn.execute("SELECT count(*) FROM fills").fetchone() == (1,)


def test_stock_rotation_ranks_outside_fixed_list_and_checks_protections(warehouse):
    now = datetime(2026, 12, 7, 15)
    with db.connect() as conn:
        weights = preset_hash(str(demo_equities.get_settings().compute.get("weights_preset", "balanced")))
        conn.execute("INSERT INTO scoring_runs (date, weights_hash) VALUES ('2026-12-04', ?)", [weights])
        for ticker, asset_class, score, price in (
            ("FIXED", "equity", 5, 102),
            ("NEW", "equity", 1, 108),
            ("WAIT", "equity", 2, 99),
            ("FUND", "etf", 10, 112),
        ):
            conn.execute("INSERT INTO instruments (ticker, asset_class, currency, exchange) "
                         "VALUES (?, ?, 'USD', 'NYSE')", [ticker, asset_class])
            conn.execute("INSERT INTO prices_daily (ticker, date, adj_close, volume) "
                         "VALUES (?, '2026-11-27', 100, 1000), (?, '2026-12-04', ?, 1000)",
                         [ticker, ticker, price])
            conn.execute("INSERT INTO indicators_daily (ticker, date, close, sma50, sma200) "
                         "VALUES (?, '2026-12-04', ?, 95, 90)", [ticker, price])
            conn.execute("INSERT INTO factor_scores (ticker, date, weights_hash, composite) "
                         "VALUES (?, '2026-12-04', ?, ?)", [ticker, weights, score])
        ranking = demo_equities.short_term_stock_ranking(conn, now)
        universe = demo_equities.ranked_equities(conn, now, stocks_only=True)
    assert list(ranking) == ["NEW", "FIXED"]

    def eligibility(symbols, *, exclusions):
        assert symbols == ["FIXED", "WAIT", "NEW"]
        return {ticker: demo_market.CashEligibility(
            instrument_id=index, minimum_margin_usd=10, minimum_exposure_usd=10,
            min_stop_loss_pct=10 if ticker == "FIXED" else 0, max_stop_loss_pct=100,
            min_take_profit_pct=0, max_take_profit_pct=100,
        ) for index, ticker in enumerate(symbols, 1)}

    broker = SimpleNamespace(eligible_cash_instruments=eligibility)
    report = demo_equities.scan_stock_rotation(ranking, broker, universe=universe)
    assert report["checked"] == 3
    assert [row["ticker"] for row in report["watchlist"]] == ["NEW"]
    assert [row["ticker"] for row in report["candidates"]] == ["WAIT", "NEW"]
    assert report["excluded_symbols"] == {"FIXED": "protection_outside_range"}


def test_dashboard_horizon_recommends_and_saves_independent_preferences(warehouse, monkeypatch):
    from stocks_tracker.toshi import demo_horizon

    monkeypatch.setattr("stocks_tracker.app.components.demo_horizon_panel.utcnow", lambda: NOW)
    stock_day = NOW.date() - timedelta(days=1)
    stocks = [f"STOCK{i}" for i in range(8)]
    monkeypatch.setattr(demo_horizon, "ranked_equities",
                        lambda *_args, **_kwargs: dict.fromkeys(stocks, (1, stock_day)))
    with db.connect() as conn:
        conn.execute("INSERT INTO bot_state (mode, state, rearm_note) VALUES (?, 'RUNNING', 'demo-fixture')",
                     [demo_dispatch.MODE])
        conn.executemany("""
            INSERT INTO indicators_daily (ticker, date, close, sma20, sma50, sma200)
            VALUES (?, ?, ?, ?, ?, ?)
        """, [(ticker, stock_day, 120, 110, 100, 90) for ticker in stocks]
            + [(BTC, stock_day, 110, 100, 90, 95)])
    page = AppTest.from_file(str(project_root() / "src/stocks_tracker/app/pages/16_toshi.py")).run()
    assert not page.exception
    tab = next(tab for tab in page.tabs if tab.label == "Horizonte Demo")
    assert [metric.value for metric in tab.metric] == ["Largo plazo · meses", "Datos insuficientes"]
    tab.selectbox[0].select("medium")
    tab.selectbox[1].select("short")
    next(button for button in page.button if button.label == "Guardar preferencia").click().run()
    assert not page.exception
    with db.connect(read_only=True) as conn:
        binding, rows = demo_horizon.selection_history(conn)
        assert binding == "demo-fixture"
        assert rows[0][0] == 1
        assert rows[0][2:] == ("medium", "short")
        assert conn.execute("SELECT COUNT(*) FROM orders").fetchone() == (0,)
