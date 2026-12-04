"""A committed write after the last checkpoint survives the VPS backup."""
import runpy
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import duckdb


def test_vps_backup_replays_wal_without_changing_original(tmp_path, monkeypatch):
    from stocks_tracker.core import config, db as db_module, locking

    path = tmp_path / "warehouse.duckdb"
    subprocess.run([sys.executable, "-c", """
import os, sys, duckdb
db = duckdb.connect(sys.argv[1])
db.execute('CREATE TABLE prices_daily(ticker VARCHAR)')
db.execute("INSERT INTO prices_daily VALUES ('BTC-USD')")
db.execute("CHECKPOINT")
db.execute("INSERT INTO prices_daily VALUES ('ETH-USD')")
os._exit(0)
""", str(path)], check=True)
    wal = path.with_suffix(".duckdb.wal")
    initial = wal.read_bytes()
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(warehouse_path=path))
    monkeypatch.setattr(db_module, "get_settings", config.get_settings)
    monkeypatch.setattr(locking, "single_writer", lambda _: nullcontext())
    script = Path(__file__).resolve().parents[1] / "scripts/vps_backup.py"
    runpy.run_path(str(script), run_name="__main__")
    copy, = (tmp_path / "backups").glob("warehouse-vps-*.duckdb")
    with duckdb.connect(str(copy), read_only=True) as db:
        assert db.execute("SELECT ticker FROM prices_daily ORDER BY ticker").fetchall() == [
            ("BTC-USD",), ("ETH-USD",)
        ]
    assert wal.read_bytes() == initial
