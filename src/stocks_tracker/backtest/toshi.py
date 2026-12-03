"""Offline-only Toshi decision layer over the existing point-in-time replay."""
import hashlib
import json
import math
import tempfile
from dataclasses import replace
from pathlib import Path

from ..compute.run_advice import calculate_policy
from ..core.config import project_root
from .advisor_replay import ReplaySpec, run_replay

STRATEGY = "toshi-advisor-cap-v1"


def report_path():
    return project_root() / "data" / "toshi-demo" / "latest.json"


def replay(conn, spec, *, max_order_eur, advisor=calculate_policy):
    if not math.isfinite(max_order_eur) or max_order_eur <= 0:
        raise ValueError("Límite por operación inválido")
    signals = []
    decisions = []

    def decide(snapshot, weights, cash, *, decision_date):
        recommendations, positions, ranking, day, universe = advisor(
            snapshot, weights, cash, decision_date=decision_date)
        accepted = []
        seen = set()
        for rec in recommendations:
            key = [str(decision_date), weights, rec.ticker]
            signal_id = hashlib.sha256(json.dumps(key).encode()).hexdigest()[:24]
            signals.append({"id": signal_id, "date": key[0], "ticker": rec.ticker,
                            "advisor": str(rec.veredicto), "reason": " · ".join(rec.motivos)})
            status, reason = "abstención", "El asesor no autoriza ejecutar"
            if rec.ticker in seen:
                reason = "Señal duplicada"
            elif day != decision_date:
                reason = "Sesión incompleta o antigua"
            elif rec.accionable:
                if rec.veredicto in ("comprar", "ampliar"):
                    amount = float(rec.importe_eur or 0)
                    if math.isfinite(amount) and amount > 0 and cash > 0:
                        accepted.append(replace(rec, importe_eur=min(amount, cash, max_order_eur)))
                        status, reason = "aceptada", "Compra limitada a efectivo y al tope local"
                    else:
                        reason = "Importe o efectivo inválido"
                elif rec.veredicto in ("vender", "reducir"):
                    accepted.append(rec)
                    status, reason = "aceptada", "Salida del asesor sobre posición simulada"
            seen.add(rec.ticker)
            decisions.append({"signal_id": signal_id, "strategy": STRATEGY, "decision": status, "reason": reason})
        return accepted, positions, ranking, day, universe

    out = run_replay(conn, spec, policy=decide, use_personal_preferences=False)
    identity = {"replay_id": out["run_id"], "strategy": STRATEGY, "max_order_eur": max_order_eur}
    run_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return {**identity, "run_id": run_id, "mode": "offline-demo-simulation", "spec": out["spec"],
            "signals": signals, "toshi_decisions": decisions,
            "replay_decisions": json.loads(out["decisions"].to_json(orient="records")),
            "operations": json.loads(out["movements"].to_json(orient="records")),
            "nav": json.loads(out["nav"].to_json(orient="records", date_format="iso")),
            "summary": out["summary"], "limitations": out["limitations"]}


def publish(report, path=None):
    """Atomic local projection; never write into the market/personal warehouse."""
    path = path or report_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            json.dump(report, f, ensure_ascii=False, allow_nan=False)
        tmp.replace(path)
    finally:
        if "tmp" in locals():
            tmp.unlink(missing_ok=True)


def main():
    import argparse

    import duckdb

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--warehouse-copy", required=True, type=Path)
    for name in ("start", "end", "weights-hash"):
        cli.add_argument("--" + name, required=True)
    cli.add_argument("--benchmark", default="VT")
    cli.add_argument("--max-order-eur", required=True, type=float)
    args = cli.parse_args()
    copy = args.warehouse_copy.resolve(strict=True)
    from ..core.config import get_settings
    warehouse = get_settings().warehouse_path.resolve()
    if warehouse.exists() and copy.samefile(warehouse):
        cli.error("Usa una copia aislada, no la base operativa")
    with duckdb.connect(str(copy), read_only=True) as conn:
        result = replay(conn, ReplaySpec(args.start, args.end, args.weights_hash,
                                        benchmark=args.benchmark), max_order_eur=args.max_order_eur)
    publish(result)
    print(result["run_id"])


if __name__ == "__main__":
    main()
