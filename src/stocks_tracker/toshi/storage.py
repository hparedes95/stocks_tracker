"""Transacciones breves sobre el almacén de Stocks Tracker."""

from contextlib import contextmanager

from ..core.db import connect


@contextmanager
def transaction():
    with connect() as db:
        db.execute("BEGIN")
        try:
            yield db
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
