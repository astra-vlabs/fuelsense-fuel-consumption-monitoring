"""Browser → server endpoints (blueprint §5.5): status, series, alerts, live stream,
display acknowledgement. All behind sign-in."""

from __future__ import annotations

import queue
import time

from flask import Blueprint, Response, abort, current_app, jsonify, request, stream_with_context

from . import insights, queries, services
from .db import get_db
from .pipeline import detector_snapshot
from .security import login_required, now_ms

bp = Blueprint("ui_api", __name__, url_prefix="/api")


def calibration_payload(cal) -> dict:
    return {
        "version": cal.version,
        "capacity_l": cal.capacity_l,
        "tank": cal.tank,
        "fitted": [{"distance_cm": d, "volume_l": v} for d, v in zip(cal.distances_cm, cal.volumes_l)],
        "reference": list(cal.reference),
    }


def config_payload(settings) -> dict:
    return {
        "version": settings.version,
        "interval_s": settings.interval_s,
        "gap_limit_ms": settings.gap_limit_ms,
        "stale_after_ms": settings.stale_after_ms,
        "window_samples": settings.window_samples,
        "short_samples": settings.short_samples,
        "threshold_rate_lpm": settings.threshold_rate_lpm,
        "iforest_score_threshold": settings.iforest_score_threshold,
        "persistence_samples": settings.persistence_samples,
        "persistence_by_method": {m: settings.persistence_for(m) for m in ("iforest", "threshold")},
        "close_clear_samples": settings.close_clear_samples,
        "frozen_at": settings.raw.get("frozen_at"),
    }


def build_status(db, sess) -> dict:
    svc = services()
    now = now_ms()
    if sess is None:
        cfg, cal = svc.store.active()
        return {"server_time_ms": now, "session": None, "connection": "no_data", "state": "no_data",
                "latest": None, "aux": None, "stats": None, "open_alerts": [], "detectors": None, "features": None,
                "config": config_payload(svc.store.settings(cfg)),
                "calibration": calibration_payload(svc.store.calibration(cal))}

    settings = svc.store.settings(sess["config_version"])
    cal = svc.store.calibration(sess["calibration_version"])
    stats = queries.session_stats(db, sess)
    latest = db.execute("SELECT * FROM measurements WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                        (sess["id"],)).fetchone()
    latest_valid = db.execute(
        "SELECT * FROM measurements WHERE session_id = ? AND quality = 'valid' ORDER BY id DESC LIMIT 1",
        (sess["id"],)).fetchone()
    open_alerts = queries.alert_rows(db, session_id=sess["id"], status="open")

    closed = sess["closed_at_ms"] is not None
    detectors = features = None
    proc_state = None
    window_fill = 0
    if not closed and latest is not None:
        proc = svc.pipeline.processor(db, sess)
        proc_state = proc.state
        window_fill = len(proc.window)
        detectors = detector_snapshot(settings, proc.last_outputs)
        features = proc.last_features

    if latest is None:
        connection = state = "no_data"
    elif closed:
        connection = state = "closed"
    elif now - latest["received_at_ms"] > settings.stale_after_ms:
        connection = state = "stale"
    else:
        connection = "live"
        state = "alert_open" if open_alerts else proc_state

    return {
        "server_time_ms": now,
        "session": dict(sess),
        "connection": connection,
        "state": state,
        "processing_state": proc_state,
        "window_fill": window_fill,
        "latest": dict(latest) if latest else None,
        "latest_valid": dict(latest_valid) if latest_valid else None,
        "aux": queries.latest_aux(db, sess["id"]),
        "stats": stats,
        "open_alerts": open_alerts,
        "detectors": detectors,
        "features": features,
        "config": config_payload(settings),
        "calibration": calibration_payload(cal),
    }


def live_insights(db, sess) -> dict:
    """The Outlook and node checks for an open session (presentation only, never fed
    back into processing)."""
    if sess is None:
        return {"session_id": None, "forecast": None, "checks": []}
    if sess["closed_at_ms"] is not None:
        return {"session_id": sess["id"], "closed": True, "forecast": None, "checks": []}
    svc = services()
    settings = svc.store.settings(sess["config_version"])
    cal = svc.store.calibration(sess["calibration_version"])
    now = now_ms()
    rows = queries.reading_rows(db, sess["id"], start_ms=now - insights.FORECAST_WINDOW_MS - settings.gap_limit_ms)
    last_rx = db.execute("SELECT MAX(received_at_ms) FROM measurements WHERE session_id = ?",
                         (sess["id"],)).fetchone()[0]
    proc_state, fill = None, 0
    if last_rx is not None:
        proc = svc.pipeline.processor(db, sess)
        proc_state, fill = proc.state, len(proc.window)
    return {
        "session_id": sess["id"],
        "server_time_ms": now,
        "forecast": insights.forecast(rows, cal, settings, now),
        "checks": insights.node_checks(rows, cal, settings, now, last_received_ms=last_rx,
                                       processing_state=proc_state, window_fill=fill),
    }


@bp.get("/insights")
@login_required
def live_insights_api():
    db = get_db()
    return jsonify(live_insights(db, queries.current_session(db, request.args.get("session"))))


@bp.get("/status")
@login_required
def status():
    db = get_db()
    return jsonify(build_status(db, queries.current_session(db, request.args.get("session"))))


@bp.get("/series")
@login_required
def series():
    db = get_db()
    sess = queries.current_session(db, request.args.get("session"))
    if sess is None:
        return jsonify(session_id=None, points=queries.columnar([]), alerts=[])
    after = request.args.get("after_id", type=int)
    rows = queries.measurement_rows(db, sess["id"], after_id=after)
    return jsonify(
        session_id=sess["id"],
        points=queries.columnar(rows),
        alerts=queries.alert_rows(db, session_id=sess["id"], limit=10_000),
    )


@bp.get("/alerts")
@login_required
def alerts():
    a = request.args
    rows = queries.alert_rows(get_db(), session_id=a.get("session"), method=a.get("method"),
                              status=a.get("status"), start_ms=a.get("from", type=int),
                              end_ms=a.get("to", type=int))
    return jsonify(alerts=rows)


@bp.get("/alerts/<int:alert_id>/evidence")
@login_required
def evidence(alert_id):
    ev = queries.alert_evidence(get_db(), alert_id)
    if ev is None:
        abort(404)
    ev["points"] = queries.columnar(ev.pop("rows"))
    return jsonify(ev)


@bp.post("/alerts/<int:alert_id>/displayed")
@login_required
def displayed(alert_id):
    """F25: the browser reports when an alert first appeared on screen."""
    body = request.get_json(silent=True) or {}
    at = body.get("displayed_at_ms")
    if isinstance(at, bool) or not isinstance(at, int):
        return jsonify(error="displayed_at_ms must be an integer"), 400
    db = get_db()
    cur = db.execute("UPDATE alerts SET displayed_at_ms = ? WHERE id = ? AND displayed_at_ms IS NULL",
                     (at, alert_id))
    row = db.execute("SELECT id, displayed_at_ms FROM alerts WHERE id = ?", (alert_id,)).fetchone()
    if row is None:
        abort(404)
    return jsonify(id=row["id"], displayed_at_ms=row["displayed_at_ms"], recorded=cur.rowcount == 1)


@bp.get("/stream")
@login_required
def stream():
    broker = services().broker
    keepalive = current_app.config["STREAM_KEEPALIVE_S"]

    def events():
        q = broker.subscribe()
        try:
            yield "retry: 2000\n\n"
            while True:
                try:
                    yield q.get(timeout=keepalive)
                except queue.Empty:
                    yield f": keepalive {int(time.time())}\n\n"
        finally:
            broker.unsubscribe(q)

    return Response(stream_with_context(events()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
