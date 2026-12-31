"""Comparación diagnóstica de impulso con los cierres que observó el motor."""

from datetime import timedelta

from .engine import MAX_BAR_GAP, MOMENTUM

WINDOW = timedelta(minutes=30)
REFERENCE_TOLERANCE = timedelta(minutes=5)


def evidence(conn, mode, ticker, bar, prior, *, now, has_position):
    """Describe ambas referencias sin intervenir en la decisión operativa."""
    previous = None
    if prior:
        previous = {"closed_at": prior[0].isoformat(), "price": prior[1]}
        if bar and timedelta(minutes=1) <= bar[0] - prior[0] <= MAX_BAR_GAP:
            previous["return_pct"] = (bar[1] / prior[1] - 1) * 100

    observed = {"window_minutes": 30, "threshold_pct": MOMENTUM * 100}
    if not bar:
        return previous, {**observed, "signal": "HOLD", "reason": "no_fresh_bar"}
    if prior and bar[0] <= prior[0]:
        return previous, {**observed, "signal": "HOLD", "reason": "bar_already_seen"}

    target = bar[0] - WINDOW
    reference = conn.execute("""
        WITH candidates AS (
            SELECT try_cast(try_cast(context AS JSON)->>'bar_closed_at' AS TIMESTAMP) AS closed_at,
                   try_cast(try_cast(context AS JSON)->>'price' AS DOUBLE) AS price, logged_at, decision_id
            FROM decision_log
            WHERE mode = ? AND ticker = ? AND logged_at >= ? AND logged_at < ?
        )
        SELECT closed_at, price FROM candidates
        WHERE closed_at BETWEEN ? AND ? AND price > 0 AND isfinite(price)
        ORDER BY closed_at DESC, logged_at DESC, decision_id DESC LIMIT 1
    """, [mode, ticker, target - REFERENCE_TOLERANCE, now,
          target - REFERENCE_TOLERANCE, target]).fetchone()
    if reference is None:
        return previous, {**observed, "signal": "HOLD", "reason": "no_30m_reference"}

    stamp, price = reference
    change = bar[1] / price - 1
    signal, reason = "HOLD", "no_signal"
    if not has_position and change >= MOMENTUM:
        signal, reason = "BUY", "positive_momentum"
    elif has_position and change <= -MOMENTUM:
        signal, reason = "CLOSE", "negative_momentum"
    return previous, {
        **observed, "signal": signal, "reason": reason, "return_pct": change * 100,
        "reference_closed_at": stamp.isoformat(), "reference_price": price,
        "observed_closed_at": bar[0].isoformat(), "observed_price": bar[1],
    }
