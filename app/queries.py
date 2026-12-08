"""Read-side queries shared by the browser API, the pages and the export."""

from __future__ import annotations

import statistics

from fuelsense.processor import METHODS

EVIDENCE_MARGIN_MS = 60_000  # F26: the minute either side of the alert


def current_session(db, session_id: str | None = None):
    if session_id:
        return db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    row = db.execute("SELECT * FROM sessions WHERE closed_at_ms IS NULL ORDER BY started_at_ms DESC LIMIT 1").fetchone()
    return row or db.execute("SELECT * FROM sessions ORDER BY started_at_ms DESC LIMIT 1").fetchone()


def _edge_volume(db, sid: str, order: str):
    vols = [r[0] for r in db.execute(
        f"SELECT volume_l FROM measurements WHERE session_id = ? AND quality = 'valid' ORDER BY id {order} LIMIT 5",
        (sid,))]
    return statistics.median(vols) if vols else None


def session_stats(db, sess) -> dict:
    sid = sess["id"]
    agg = db.execute(
        "SELECT COUNT(*) AS n, SUM(quality = 'valid') AS valid, MIN(acquired_at_ms) AS first_ms, "
        "MAX(acquired_at_ms) AS last_ms, MAX(received_at_ms) AS last_received_ms "
        "FROM measurements WHERE session_id = ?", (sid,)).fetchone()
    by_quality = {r["quality"]: r["n"] for r in db.execute(
        "SELECT quality, COUNT(*) AS n FROM measurements WHERE session_id = ? GROUP BY quality", (sid,))}
    alerts = {r["method"]: r["n"] for r in db.execute(
        "SELECT method, COUNT(*) AS n FROM alerts WHERE session_id = ? GROUP BY method", (sid,))}
    start_v, end_v = _edge_volume(db, sid, "ASC"), _edge_volume(db, sid, "DESC")
    n = agg["n"] or 0
    return {
        "records": n,
        "valid": agg["valid"] or 0,
        "valid_share": (agg["valid"] or 0) / n if n else None,
        "by_quality": by_quality,
        "first_ms": agg["first_ms"],
        "last_ms": agg["last_ms"],
        "last_received_ms": agg["last_received_ms"],
        "duration_ms": (agg["last_ms"] - agg["first_ms"]) if n else None,
        "start_volume_l": start_v,
        "end_volume_l": end_v,
        "net_depletion_l": (start_v - end_v) if start_v is not None and end_v is not None else None,
        "alerts": {m: alerts.get(m, 0) for m in METHODS},
    }


def latest_aux(db, sid: str):
    """The newest values from the node's other sensors, or None if it has none."""
    row = db.execute(
        "SELECT acquired_at_ms, water_raw, temperature_c, humidity_pct FROM measurements "
        "WHERE session_id = ? AND (water_raw IS NOT NULL OR temperature_c IS NOT NULL OR humidity_pct IS NOT NULL) "
        "ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
    return dict(row) if row else None


def list_sessions(db) -> list[dict]:
    out = []
    for s in db.execute("SELECT * FROM sessions ORDER BY started_at_ms DESC").fetchall():
        out.append({**dict(s), "stats": session_stats(db, s)})
    return out


SERIES_SQL = """
SELECT m.id, m.sample_id, m.acquired_at_ms, m.received_at_ms, m.distance_cm, m.sensor_status,
       m.volume_l, m.quality, m.water_raw, m.temperature_c, m.humidity_pct,
       i.score AS if_score, i.raw_flag AS if_raw, i.final_flag AS if_flag,
       t.score AS rate, t.raw_flag AS th_raw, t.final_flag AS th_flag
FROM measurements m
LEFT JOIN detector_outputs i ON i.measurement_id = m.id AND i.method = 'iforest'
LEFT JOIN detector_outputs t ON t.measurement_id = m.id AND t.method = 'threshold'
WHERE m.session_id = ? {extra}
ORDER BY m.id
"""


def measurement_rows(db, sid: str, start_ms: int | None = None, end_ms: int | None = None,
                     after_id: int | None = None) -> list[dict]:
    extra, args = "", [sid]
    if start_ms is not None:
        extra += " AND m.acquired_at_ms >= ?"
        args.append(start_ms)
    if end_ms is not None:
        extra += " AND m.acquired_at_ms <= ?"
        args.append(end_ms)
    if after_id is not None:
        extra += " AND m.id > ?"
        args.append(after_id)
    return [dict(r) for r in db.execute(SERIES_SQL.format(extra=extra), args)]


def reading_rows(db, sid: str, start_ms: int | None = None) -> list[dict]:
    """The measurement columns the analytics need, without the detector join."""
    q = ("SELECT acquired_at_ms, received_at_ms, distance_cm, volume_l, quality, water_raw "
         "FROM measurements WHERE session_id = ?")
    args = [sid]
    if start_ms is not None:
        q += " AND received_at_ms >= ?"
        args.append(start_ms)
    return [dict(r) for r in db.execute(q + " ORDER BY id", args)]


def columnar(rows: list[dict]) -> dict:
    keys = ("id", "sample_id", "acquired_at_ms", "received_at_ms", "distance_cm", "volume_l", "quality",
            "if_score", "if_flag", "rate", "th_flag", "water_raw", "temperature_c", "humidity_pct")
    return {k: [r[k] for r in rows] for k in keys}


def alert_rows(db, session_id=None, method=None, status=None, start_ms=None, end_ms=None, limit=500) -> list[dict]:
    q, args = "SELECT * FROM alerts WHERE 1 = 1", []
    for col, val in (("session_id", session_id), ("method", method), ("status", status)):
        if val:
            q += f" AND {col} = ?"
            args.append(val)
    if start_ms is not None:
        q += " AND onset_at_ms >= ?"
        args.append(start_ms)
    if end_ms is not None:
        q += " AND onset_at_ms <= ?"
        args.append(end_ms)
    q += " ORDER BY onset_at_ms DESC LIMIT ?"
    args.append(limit)
    return [dict(r) for r in db.execute(q, args)]


def alert_evidence(db, alert_id: int):
    alert = db.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
    if alert is None:
        return None
    alert = dict(alert)
    sess = db.execute("SELECT * FROM sessions WHERE id = ?", (alert["session_id"],)).fetchone()
    end = alert["closed_at_ms"]
    if end is None:
        end = db.execute("SELECT MAX(acquired_at_ms) FROM measurements WHERE session_id = ?",
                         (alert["session_id"],)).fetchone()[0] or alert["onset_at_ms"]
    rows = measurement_rows(db, alert["session_id"], alert["onset_at_ms"] - EVIDENCE_MARGIN_MS,
                            end + EVIDENCE_MARGIN_MS)
    duration = end - alert["onset_at_ms"]
    return {
        "alert": alert,
        "session": dict(sess),
        "end_ms": end,
        "duration_ms": duration,
        "change_l": alert["start_volume_l"] - alert["last_volume_l"],
        "latency_ms": (alert["displayed_at_ms"] - alert["onset_at_ms"]) if alert["displayed_at_ms"] else None,
        "rows": rows,
    }
