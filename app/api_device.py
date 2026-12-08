"""Node → server endpoints (blueprint §5.5): sessions and readings.

Every call carries ``X-Device-Id`` and ``X-Device-Key`` headers (F7).
Readings responses: 201 created · 200 duplicate acknowledged · 400 bad input ·
401 unauthorised · 404 unknown session · 409 closed session.
"""

from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from . import services
from .db import get_db
from .security import check_device_key, now_ms

bp = Blueprint("device", __name__, url_prefix="/api/v1")


@bp.before_request
def authenticate_device():
    device_id = request.headers.get("X-Device-Id", "")
    key = request.headers.get("X-Device-Key", "")
    row = get_db().execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone() if device_id else None
    if row is None or not row["active"] or not check_device_key(row["key_hash"], key):
        return jsonify(status="unauthorised", error="unknown, inactive or wrongly keyed device"), 401
    g.device = row
    return None


@bp.post("/sessions")
def start_session():
    body = request.get_json(silent=True) or {}
    note = body.get("note") if isinstance(body.get("note"), str) else None
    sess = services().pipeline.start_session(get_db(), g.device["id"], now_ms(), (note or "")[:200] or None)
    settings = services().store.settings(sess["config_version"])
    return jsonify(
        status="created",
        session_id=sess["id"],
        server_time_ms=now_ms(),  # the node has no internet clock; it offsets millis() by this
        interval_s=settings.interval_s,
        config_version=sess["config_version"],
        calibration_version=sess["calibration_version"],
    ), 201


@bp.post("/sessions/<sid>/close")
def close_session(sid):
    db = get_db()
    sess = db.execute("SELECT * FROM sessions WHERE id = ? AND device_id = ?", (sid, g.device["id"])).fetchone()
    if sess is None:
        return jsonify(status="unknown_session"), 404
    if sess["closed_at_ms"] is not None:
        return jsonify(status="closed_session"), 409
    services().pipeline.close_session(db, sess, now_ms())
    return jsonify(status="closed", session_id=sid)


@bp.post("/readings")
def post_reading():
    payload = request.get_json(silent=True)
    if payload is None:
        return jsonify(status="bad_input", error="body must be JSON"), 400
    code, body = services().pipeline.ingest(get_db(), g.device["id"], payload, now_ms())
    return jsonify(body), code
