"""Pages: live dashboard, alerts, evidence, sessions, export and administration."""

from __future__ import annotations

import json
import re
from datetime import datetime

from flask import Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, url_for

from . import insights, queries, services
from .api_ui import build_status, calibration_payload, config_payload, live_insights
from .db import get_db, transaction
from .export import session_csv
from .filters import LABEL_NAMES
from .notify import MAX_RECIPIENTS, load_config, notifier_for, save_settings, valid_email
from .notify import log as mail_log
from .security import admin_required, hash_device_key, hash_password, login_required, new_device_key, now_ms

bp = Blueprint("views", __name__)


def _date_ms(value: str | None, end_of_day=False):
    if not value:
        return None
    try:
        d = datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return None
    if end_of_day:
        d = d.replace(hour=23, minute=59, second=59, microsecond=999000)
    return int(d.timestamp() * 1000)


@bp.get("/")
@login_required
def dashboard():
    db = get_db()
    sess = queries.current_session(db, request.args.get("session"))
    initial = build_status(db, sess)
    initial["insights"] = live_insights(db, sess)
    return render_template("dashboard.html", initial=initial)


@bp.get("/alerts")
@login_required
def alerts():
    db = get_db()
    f = {k: request.args.get(k, "") for k in ("session", "method", "status", "from", "to")}
    rows = queries.alert_rows(db, session_id=f["session"] or None, method=f["method"] or None,
                              status=f["status"] or None, start_ms=_date_ms(f["from"]),
                              end_ms=_date_ms(f["to"], end_of_day=True))
    sessions = db.execute("SELECT id, started_at_ms FROM sessions ORDER BY started_at_ms DESC").fetchall()
    counts = {r["status"]: r["n"] for r in db.execute("SELECT status, COUNT(*) AS n FROM alerts GROUP BY status")}
    return render_template("alerts.html", alerts=rows, filters=f, sessions=sessions, counts=counts)


@bp.get("/alerts/<int:alert_id>")
@login_required
def alert_detail(alert_id):
    db = get_db()
    ev = queries.alert_evidence(db, alert_id)
    if ev is None:
        abort(404)
    store = services().store
    settings = store.settings(ev["session"]["config_version"])
    cal = store.calibration(ev["session"]["calibration_version"])
    payload = {
        "alert": ev["alert"], "end_ms": ev["end_ms"],
        "points": queries.columnar(ev["rows"]),
        "config": config_payload(settings), "calibration": calibration_payload(cal),
    }
    return render_template("evidence.html", ev=ev, settings=settings, payload=payload)


@bp.post("/alerts/<int:alert_id>/label")
@admin_required
def label_alert(alert_id):
    label = request.form.get("label") or None
    if label is not None and label not in LABEL_NAMES:
        abort(400)
    db = get_db()
    db.execute("UPDATE alerts SET label = ? WHERE id = ?", (label, alert_id))
    flash("Label saved. Labels are for evaluation only and never change processing.", "info")
    return redirect(url_for("views.alert_detail", alert_id=alert_id))


@bp.get("/sessions")
@login_required
def sessions():
    return render_template("sessions.html", sessions=queries.list_sessions(get_db()))


@bp.get("/sessions/<sid>")
@login_required
def session_detail(sid):
    db = get_db()
    sess = db.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
    if sess is None:
        abort(404)
    store = services().store
    settings = store.settings(sess["config_version"])
    cal = store.calibration(sess["calibration_version"])
    rows = queries.reading_rows(db, sid)
    analysis = insights.phases(rows, cal, settings)
    payload = {
        "session": dict(sess),
        "points": queries.columnar(queries.measurement_rows(db, sid)),
        "alerts": queries.alert_rows(db, session_id=sid, limit=10_000),
        "segments": analysis["segments"],
        "rises": analysis["rises"],
        "config": config_payload(settings), "calibration": calibration_payload(cal),
    }
    return render_template("session.html", sess=sess, stats=queries.session_stats(db, sess),
                           alerts=payload["alerts"], payload=payload, analysis=analysis,
                           cadence=insights.cadence(rows, settings), capacity=cal.capacity_l)


# --- insights across sessions ----------------------------------------------------------
_DIGESTS: dict = {}  # (session, records, closed_at) -> digest; a closed session never changes


def _digest(db, sess, records, cal, settings):
    key = (sess["id"], records, sess["closed_at_ms"])
    if key not in _DIGESTS:
        if len(_DIGESTS) > 512:
            _DIGESTS.clear()
        _DIGESTS[key] = insights.session_digest(queries.reading_rows(db, sess["id"]), cal, settings)
    return _DIGESTS[key]


@bp.get("/insights")
@login_required
def insights_page():
    """Every session of one tank side by side: volume small multiples, phases, data
    quality and how the two detectors compare. Volumes are only ever summed within one
    tank (device and calibration), never across tanks."""
    db = get_db()
    store = services().store
    groups: dict = {}
    for s in db.execute("SELECT * FROM sessions ORDER BY started_at_ms DESC").fetchall():
        key = f"{s['device_id']}~{s['calibration_version']}"
        if key not in groups:
            cal = store.calibration(s["calibration_version"])
            groups[key] = {"key": key, "device_id": s["device_id"], "calibration": s["calibration_version"],
                           "name": (cal.tank.get("name") or "Tank").split(" (")[0], "cal": cal, "sessions": []}
        groups[key]["sessions"].append(s)
    if not groups:
        return render_template("insights.html", group=None, groups=[])
    group = groups.get(request.args.get("tank")) or next(iter(groups.values()))
    cal = group["cal"]
    cards = []
    for s in group["sessions"]:
        stats = queries.session_stats(db, s)
        digest = _digest(db, s, stats["records"], cal, store.settings(s["config_version"]))
        cards.append({"session": dict(s), "stats": stats, **digest})
    sids = {s["id"] for s in group["sessions"]}
    alerts = [a for a in queries.alert_rows(db, limit=1_000_000) if a["session_id"] in sids]
    now = now_ms()
    for c in cards:
        c["alerts"] = [{"method": a["method"], "onset_at_ms": a["onset_at_ms"], "closed_at_ms": a["closed_at_ms"]}
                       for a in alerts if a["session_id"] == c["session"]["id"]]
    phased = [c["phases"] for c in cards if c["phases"]]
    drain_ms = sum(p["draining"]["ms"] for p in phased)
    drained = sum(p["draining"]["net_depletion_l"] for p in phased)
    totals = {
        "sessions": len(cards),
        "duration_ms": sum(c["stats"]["duration_ms"] or 0 for c in cards),
        "records": sum(c["stats"]["records"] for c in cards),
        "valid": sum(c["stats"]["valid"] for c in cards),
        "drained_l": drained,
        "drain_rate_lpm": drained / drain_ms * 60_000 if drain_ms else None,
        "rises": sum(p["rising"]["count"] for p in phased),
        "gained_l": sum(p["rising"]["gain_l"] for p in phased),
        "alerts": len(alerts),
    }
    payload = {
        "capacity_l": cal.capacity_l,
        "sessions": [{"id": c["session"]["id"], "started_at_ms": c["session"]["started_at_ms"],
                      "closed": c["session"]["closed_at_ms"] is not None, "series": c["series"],
                      "alerts": c["alerts"], "quality": c["quality"]} for c in cards],
        "latency": insights.display_latency(alerts),
        "events": insights.alert_events(alerts, now),
    }
    return render_template("insights.html", group=group, groups=list(groups.values()), cards=cards,
                           totals=totals, methods=insights.method_summary(alerts), payload=payload,
                           capacity=cal.capacity_l)


@bp.get("/sessions/<sid>/export.csv")
@login_required
def export_session(sid):
    db = get_db()
    sess = db.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
    if sess is None:
        abort(404)
    body = session_csv(db, sess, services().store.settings(sess["config_version"]), now_ms())
    return Response(body, mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{sid}.csv"'})


@bp.post("/sessions/<sid>/close")
@admin_required
def close_session(sid):
    db = get_db()
    sess = db.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
    if sess is None:
        abort(404)
    if sess["closed_at_ms"] is None:
        services().pipeline.close_session(db, sess, now_ms())
        flash(f"Session {sid} closed. The node will start a new session on its next reading.", "info")
    return redirect(url_for("views.session_detail", sid=sid))


# --- administration ----------------------------------------------------------------
def _admin_context(**extra):
    db = get_db()
    store = services().store
    cfg, cal = store.active()
    settings = store.settings(cfg)
    return dict(
        devices=db.execute("SELECT * FROM devices ORDER BY created_at_ms").fetchall(),
        users=db.execute("SELECT id, username, role, created_at_ms FROM users ORDER BY username").fetchall(),
        settings=settings,
        provenance=json.dumps(settings.raw.get("provenance", {}).get("libraries", {})),
        calibration=calibration_payload(store.calibration(cal)),
        mail=load_config(current_app.config["MAIL_CONFIG"]).public(),
        mail_status=notifier_for(current_app._get_current_object()).status(),
        **extra,
    )


@bp.get("/admin")
@admin_required
def admin():
    return render_template("admin.html", **_admin_context())


@bp.post("/admin/devices")
@admin_required
def register_device():
    device_id = request.form.get("device_id", "").strip()
    name = request.form.get("name", "").strip() or device_id
    if not device_id or len(device_id) > 64:
        flash("Device ID is required (up to 64 characters).", "error")
        return redirect(url_for("views.admin"))
    db = get_db()
    if db.execute("SELECT 1 FROM devices WHERE id = ?", (device_id,)).fetchone():
        flash(f"Device {device_id} is already registered.", "error")
        return redirect(url_for("views.admin"))
    key = new_device_key()
    with transaction(db):
        db.execute("INSERT INTO devices (id, name, key_hash, active, created_at_ms) VALUES (?, ?, ?, 1, ?)",
                   (device_id, name, hash_device_key(key), now_ms()))
    return render_template("admin.html", **_admin_context(new_device={"id": device_id, "key": key}))


@bp.post("/admin/devices/<device_id>/toggle")
@admin_required
def toggle_device(device_id):
    get_db().execute("UPDATE devices SET active = 1 - active WHERE id = ?", (device_id,))
    return redirect(url_for("views.admin"))


@bp.post("/admin/users")
@admin_required
def create_user():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    role = request.form.get("role", "viewer")
    if not username or len(password) < 8 or role not in ("admin", "viewer"):
        flash("Username, a password of at least 8 characters and a role are required.", "error")
        return redirect(url_for("views.admin"))
    db = get_db()
    if db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        flash(f"User {username} already exists.", "error")
        return redirect(url_for("views.admin"))
    db.execute("INSERT INTO users (username, password_hash, role, created_at_ms) VALUES (?, ?, ?, ?)",
               (username, hash_password(password), role, now_ms()))
    flash(f"User {username} created.", "info")
    return redirect(url_for("views.admin"))


@bp.post("/admin/mail")
@admin_required
def mail_settings():
    """Recipients, on/off and the dashboard address used in links. The SMTP server and its
    password are only ever edited in instance/mail.json, never through the browser."""
    back = redirect(url_for("views.admin") + "#mail")
    seen, recipients = set(), []
    for r in re.split(r"[,;\s]+", request.form.get("recipients", "")):
        if r and r.lower() not in seen:
            seen.add(r.lower())
            recipients.append(r)
    bad = [r for r in recipients if not valid_email(r)]
    if bad:
        flash(f"Not an email address: {', '.join(bad[:5])}. Nothing was saved.", "error")
        return back
    if len(recipients) > MAX_RECIPIENTS:
        flash(f"Up to {MAX_RECIPIENTS} recipients. Nothing was saved.", "error")
        return back
    url = request.form.get("dashboard_url", "").strip().rstrip("/")
    if url and not re.fullmatch(r"https?://[^\s<>\"']+", url):
        flash("The dashboard address must start with http:// or https://. Nothing was saved.", "error")
        return back
    enabled = request.form.get("enabled") == "on"
    save_settings(current_app.config["MAIL_CONFIG"], recipients=recipients, enabled=enabled, dashboard_url=url)
    mail_log.info("settings changed by %s: %s, %d recipient(s)", g.user["username"], "on" if enabled else "off",
                  len(recipients))
    flash("Email settings saved." if enabled or not recipients else "Saved. Email alerts are off.", "info")
    return back


@bp.post("/admin/mail/test")
@admin_required
def mail_test():
    ok, message = notifier_for(current_app._get_current_object()).send_test()
    flash(message, "info" if ok else "error")
    return redirect(url_for("views.admin") + "#mail")


@bp.app_errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403, message="You need an administrator account for this page."), 403


@bp.app_errorhandler(404)
def not_found(_e):
    if request.path.startswith("/api/"):
        return {"error": "not found"}, 404
    return render_template("error.html", code=404, message="That page does not exist."), 404
