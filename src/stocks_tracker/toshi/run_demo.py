"""Entrada de systemd y controles locales para eToro Demo."""

import argparse
import json
import os
import sys
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from ..core import db
from ..core.observability import emit
from ..core.timeutils import utcnow
from .demo_cycle import (
    ConfigurationError,
    configured_cycle,
    configured_gateway,
    configured_policy,
    set_state,
)
from .demo_dispatch import MODE
from .demo_equities import ranked_equities, scan_stock_rotation, short_term_stock_ranking
from .demo_market import EtoroDemoMarket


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


def _report_check(problem: str | None, success: str) -> int:
    if problem is not None:
        print(f"Toshi Demo: {problem}.", file=sys.stderr)
        return 1
    print(f"Toshi Demo: {success}.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Toshi eToro Demo")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="comprueba las conexiones sin enviar órdenes")
    group.add_argument("--check-gateway", action="store_true", help="comprueba solo la ruta Demo de OpenClaw")
    group.add_argument("--list-equity-universe", action="store_true",
                       help="lista las acciones y ETF activos con precios para investigar")
    group.add_argument("--check-ranked-equities", action="store_true",
                       help="verifica elegibilidad Demo del ranking sin enviar órdenes")
    group.add_argument("--scan-stock-rotation", action="store_true",
                       help="propone acciones por impulso de cinco sesiones sin enviar órdenes")
    group.add_argument("--print-gateway-cap", action="store_true", help="muestra los límites del Gateway según la política")
    group.add_argument("--enable", action="store_true", help="habilita eToro Demo")
    group.add_argument("--halt", action="store_true", help="para el despacho y conserva la conciliación")
    group.add_argument("--disable", action="store_true", help="deshabilita nuevos envíos")
    args = parser.parse_args()
    if args.halt or args.disable:
        set_state("HALTED" if args.halt else "DISABLED")
        return 0
    try:
        if args.scan_stock_rotation:
            now = utcnow()
            with db.connect(read_only=True) as conn:
                universe = ranked_equities(conn, now, stocks_only=True)
                ranking = short_term_stock_ranking(conn, now, ranking=universe)
            identity = json.loads(Path(os.environ["TOSHI_DEMO_POLICY"]).read_text(encoding="utf-8"))
            broker = EtoroDemoMarket(
                os.environ["TOSHI_ETORO_APP_KEY"], os.environ["TOSHI_ETORO_USER_KEY"],
                account_id=identity["account_id"], customer_id=identity["customer_id"],
            )
            result = scan_stock_rotation(ranking, broker, universe=universe)
            if result is None:
                return _report_check("eToro no confirmó la elegibilidad de un lote de acciones", "")
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.check_ranked_equities:
            with db.connect(read_only=True) as conn:
                ranking = ranked_equities(conn, utcnow())
            symbols = list(ranking)[:100]
            exclusions = {}
            eligible = configured_cycle().broker.eligible_cash_instruments(symbols, exclusions=exclusions)
            if eligible is None:
                return _report_check("eToro no confirmó la elegibilidad de los productos", "")
            print(json.dumps({
                "checked": len(symbols), "ranked": len(ranking), "excluded_by_reason": Counter(exclusions.values()),
                "excluded_symbols": exclusions, "candidates": [
                    {"ticker": ticker, "score": ranking[ticker][0], "ranking_date": ranking[ticker][1].isoformat(),
                     **eligible[ticker].model_dump()} for ticker in symbols if ticker in eligible
                ],
            }, ensure_ascii=False))
            return 0
        if args.list_equity_universe:
            with db.connect(read_only=True) as conn:
                assets = conn.execute("""
                    SELECT i.ticker, i.asset_class, i.exchange, i.currency, max(p.date) AS last_price_date
                    FROM instruments i JOIN prices_daily p USING (ticker)
                    WHERE i.is_active AND i.asset_class IN ('equity', 'etf')
                      AND isfinite(p.adj_close) AND p.adj_close > 0
                    GROUP BY i.ticker, i.asset_class, i.exchange, i.currency
                    ORDER BY i.ticker
                """).df()
            print(assets.to_json(orient="records", date_format="iso"))
            return 0
        if args.print_gateway_cap:
            policy = configured_policy()
            if policy.gateway_cap_usd is None:
                print(f"TOSHI_DEMO_GATEWAY_MAX_RISK_PCT={policy.max_risk_per_trade_pct}")
                print(f"TOSHI_DEMO_GATEWAY_COST_RESERVE_USD={policy.cost_reserve_usd}")
                print(f"TOSHI_DEMO_GATEWAY_COST_RESERVE_PCT={policy.cost_reserve_pct}")
            else:
                print(f"TOSHI_DEMO_MAX_USD={policy.gateway_cap_usd:.2f}")
            if policy.trade_options:
                print("TOSHI_DEMO_PRODUCTS=" + json.dumps(policy.gateway_products, separators=(",", ":")))
            return 0
        if args.check:
            return _report_check(configured_cycle().preflight_problem(), "conexiones de lectura verificadas")
        if args.check_gateway:
            return _report_check(configured_gateway().readiness_problem(), "ruta de OpenClaw verificada")
        with _cycle_lock():
            with db.connect(read_only=True) as conn:
                active = conn.execute("SELECT state FROM bot_state WHERE mode = ?", [MODE]).fetchone()
            if active is None and not args.enable:
                return 0
            cycle = configured_cycle()
            if args.enable:
                if cycle.policy.stopped:
                    print("Toshi Demo: STOP activo.", file=sys.stderr)
                    return 1
                if _report_check(cycle.preflight_problem(require_write=True), "conexiones Demo verificadas") != 0:
                    return 1
                set_state("RUNNING", policy=cycle.policy)
                return 0
            result = cycle.run()
            emit("toshi.demo_cycle", status=result)
            print(f"Toshi Demo: {result}")
            return 0
    except CycleBusy:
        return db.EXIT_OCUPADO
    except ConfigurationError as exc:
        if not (args.check or args.check_gateway or args.print_gateway_cap
                or args.list_equity_universe or args.check_ranked_equities or args.scan_stock_rotation):
            emit("toshi.demo_configuration_unavailable")
        print(f"Toshi Demo: {exc}.", file=sys.stderr)
        return 1
    except (KeyError, OSError, TypeError, ValueError):
        if not (args.check or args.check_gateway or args.print_gateway_cap
                or args.list_equity_universe or args.check_ranked_equities or args.scan_stock_rotation):
            emit("toshi.demo_configuration_unavailable")
        print("Toshi Demo: revisa la política y las variables Demo del servicio.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    db.arrancar(main)
