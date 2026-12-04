"""Entrada de systemd y controles locales para eToro Demo."""

import argparse
import sys
from contextlib import contextmanager

from ..core import db
from ..core.observability import emit
from .demo_cycle import configured_cycle, set_state
from .demo_dispatch import MODE


class CycleBusy(RuntimeError):
    """Otra instancia mantiene el bloqueo del ciclo."""


@contextmanager
def _cycle_lock():
    # El temporizador Demo se instala en Linux. El kernel libera el bloqueo
    # aunque el proceso se termine durante una llamada al bróker.
    import fcntl

    path = db.get_settings().warehouse_path.with_suffix(".toshi-demo.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CycleBusy from None
        yield


def main() -> int:
    parser = argparse.ArgumentParser(description="Toshi eToro Demo")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="comprueba las conexiones sin enviar órdenes")
    group.add_argument("--enable", action="store_true", help="habilita eToro Demo")
    group.add_argument("--halt", action="store_true", help="para el despacho y conserva la conciliación")
    group.add_argument("--disable", action="store_true", help="deshabilita nuevos envíos")
    args = parser.parse_args()
    if args.halt or args.disable:
        set_state("HALTED" if args.halt else "DISABLED")
        return 0
    try:
        with _cycle_lock():
            with db.connect(read_only=True) as conn:
                active = conn.execute("SELECT state FROM bot_state WHERE mode = ?", [MODE]).fetchone()
            if active is None and not (args.check or args.enable):
                return 0
            cycle = configured_cycle()
            if args.check or args.enable:
                if not cycle.check():
                    print("Toshi Demo: no se pudo verificar el Gateway o la cartera eToro.", file=sys.stderr)
                    return 1
                if args.enable:
                    if cycle.policy.stopped:
                        print("Toshi Demo: STOP activo.", file=sys.stderr)
                        return 1
                    set_state("RUNNING", policy=cycle.policy)
                print("Toshi Demo: conexiones de lectura verificadas.")
                return 0
            result = cycle.run()
            emit("toshi.demo_cycle", status=result)
            print(f"Toshi Demo: {result}")
            return 0
    except CycleBusy:
        return db.EXIT_OCUPADO
    except (KeyError, OSError, ValueError):
        emit("toshi.demo_configuration_unavailable")
        print("Toshi Demo: revisa la política y las variables Demo del servicio.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    db.arrancar(main)
