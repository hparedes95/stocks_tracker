"""Create and restore-test a local warehouse snapshot under Tracker's writer lock."""
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from stocks_tracker.core.config import get_settings
from stocks_tracker.core.db import verificar_backup
from stocks_tracker.core.locking import single_writer


def main():
    os.umask(0o077)
    source = get_settings().warehouse_path
    folder = source.parent / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = folder / f"{source.stem}-vps-{tag}.duckdb"
    with tempfile.TemporaryDirectory(prefix="snapshot-", dir=folder) as temp:
        staging = Path(temp) / "snapshot.duckdb"
        with single_writer("backup-vps"):
            if not source.is_file():
                raise RuntimeError("Almacén no inicializado")
            # DuckDB's shared file lock rules out even a non-cooperating writer.
            with duckdb.connect(str(source), read_only=True) as db:
                if not db.execute("SELECT EXISTS (SELECT 1 FROM prices_daily)").fetchone()[0]:
                    raise RuntimeError("Sin precios: se difiere la copia")
                wal = source.with_name(source.name + ".wal")
                wal_size = wal.stat().st_size if wal.exists() else 0
                if shutil.disk_usage(folder).free < 3 * (source.stat().st_size + wal_size):
                    raise RuntimeError("Espacio insuficiente para copia y simulacro")
                files = [(source, staging)]
                if wal_size:
                    files.append((wal, staging.with_name(staging.name + ".wal")))
                for src, dst in files:
                    with dst.open("xb") as out, src.open("rb") as original:
                        shutil.copyfileobj(original, out)
                        out.flush()
                        os.fsync(out.fileno())
        if wal_size:
            # Recover committed transactions on the private copy, not the live DB.
            with duckdb.connect(str(staging)) as db:
                db.execute("CHECKPOINT")
            if staging.with_name(staging.name + ".wal").exists():
                raise RuntimeError("WAL no consolidado en la copia")
        pending = folder / f".pending-vps-{tag}.duckdb"
        os.replace(staging, pending)
        try:
            restored = verificar_backup(pending)
            os.replace(pending, target)
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            pending.unlink(missing_ok=True)
    for old in sorted(folder.glob(f"{source.stem}-vps-????????T??????Z.duckdb"), reverse=True)[14:]:
        old.unlink()
    print(f"Copia verificada: {target.name}; {restored['tables']} tablas")


if __name__ == "__main__":
    main()
