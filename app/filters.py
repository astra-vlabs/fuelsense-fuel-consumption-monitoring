"""Jinja formatting helpers. Missing values render as an em dash, never as zero."""

from __future__ import annotations

from datetime import datetime

DASH = "—"

METHOD_NAMES = {"iforest": "Isolation Forest", "threshold": "Threshold baseline"}
STATUS_NAMES = {"open": "Open", "closed": "Closed", "interrupted": "Interrupted"}
QUALITY_NAMES = {"valid": "Valid", "sensor_error": "Sensor error",
                 "out_of_range": "Out of range", "spike": "Spike"}
LABEL_NAMES = {"true_event": "True event", "false_alert": "False alert", "unsure": "Unsure"}


def fmt_time(ms, fmt="%H:%M:%S"):
    if ms is None:
        return DASH
    return datetime.fromtimestamp(ms / 1000).strftime(fmt)


def fmt_datetime(ms):
    return fmt_time(ms, "%d %b %Y, %H:%M:%S")


def fmt_date(ms):
    return fmt_time(ms, "%d %b %Y")


def fmt_duration(ms):
    if ms is None:
        return DASH
    s = int(round(ms / 1000))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} h {m:02d} min"
    if m:
        return f"{m} min {s:02d} s"
    return f"{s} s"


def fmt_num(v, digits=1, unit=""):
    if v is None:
        return DASH
    out = f"{v:,.{digits}f}"
    return f"{out} {unit}" if unit else out


def register_filters(app):
    app.jinja_env.filters.update(
        time=fmt_time, datetime=fmt_datetime, date=fmt_date, duration=fmt_duration, num=fmt_num,
        method_name=lambda m: METHOD_NAMES.get(m, m),
        status_name=lambda s: STATUS_NAMES.get(s, s),
        quality_name=lambda q: QUALITY_NAMES.get(q, q),
        label_name=lambda l: LABEL_NAMES.get(l, DASH) if l else DASH,
    )
    app.jinja_env.globals.update(METHOD_NAMES=METHOD_NAMES, LABEL_NAMES=LABEL_NAMES)
