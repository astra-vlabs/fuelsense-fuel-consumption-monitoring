"""Read-only analytics behind the Outlook, the node checks, the session analysis and the
Insights page.

Presentation only. Nothing here feeds detection (F35) or reads reference labels (§5.2),
missing readings stay missing (never zero), and a fall in volume is "net depletion",
never "consumption" (F15): only the offline evaluation knows which intervals were
normal discharge. Recommendations are about the sensor node and the data, never about
the cause of a loss (§1.1, F22).
"""

from __future__ import annotations

import math
import statistics
from bisect import bisect_left, bisect_right
from collections import defaultdict

from fuelsense.processor import METHODS

Z90 = 1.645  # two-sided 90 % interval
FORECAST_WINDOW_MS = 300_000  # the projection fits the last five minutes
FORECAST_MIN_POINTS = 20
FORECAST_MIN_SPAN_MS = 30_000
HORIZON_MS = 24 * 3_600_000  # beyond a day the projection says so instead of a time
CHECK_WINDOW_MS = 120_000  # node checks look at the last two minutes
PHASE_BIN_MS = 10_000
PHASE_HALF_BINS = 2  # slope across 40 s of medians
PHASE_MIN_SEGMENT_MS = 30_000
PHASE_Z = 2.0
RATE_FLOOR_SHARE = 0.001  # slower than 0.1 % of capacity per minute counts as steady
RISE_MIN_SHARE = 0.02  # a level rise of at least 2 % of capacity is reported
RISE_MAX_GAP_MS = 120_000  # a jump across a gap this short still counts as a rise
PROBE_WET_RAW = 200  # resistive probe on A0 (0-1023); fully wetted it read 462 on the bench
PROBE_DRY_RAW = 60
LATENCY_TARGET_MS = 30_000  # §2.2: p95 alert latency


# ------------------------------------------------------------------ helpers
def _valid(rows) -> list[tuple[int, float]]:
    return [(r["acquired_at_ms"], r["volume_l"]) for r in rows
            if r["quality"] == "valid" and r["volume_l"] is not None]


def _fit(points, t_ref):
    """Least-squares line through (t, v) with t in minutes from t_ref.

    Returns (volume at t_ref, slope in L/min, slope standard error, residual sd), or
    None. The standard error is widened for serially correlated noise (lag-1
    autocorrelation of the residuals), so a wobbling sensor never looks precise."""
    n = len(points)
    if n < 3:
        return None
    xs = [(t - t_ref) / 60_000 for t, _ in points]
    ys = [v for _, v in points]
    xm, ym = sum(xs) / n, sum(ys) / n
    sxx = sum((x - xm) ** 2 for x in xs)
    if sxx <= 0:
        return None
    b = sum((x - xm) * (y - ym) for x, y in zip(xs, ys)) / sxx
    a = ym - b * xm
    res = [y - (a + b * x) for x, y in zip(xs, ys)]
    sse = sum(r * r for r in res)
    s2 = sse / (n - 2)
    rho = sum(res[i] * res[i - 1] for i in range(1, n)) / sse if sse > 0 else 0.0
    rho = min(max(rho, 0.0), 0.9)
    return a, b, math.sqrt(s2 / sxx * (1 + rho) / (1 - rho)), math.sqrt(s2)


def _direction(rate: float, se: float, floor: float, z: float) -> str:
    """rate is net depletion in L/min (positive = the level is falling)."""
    if rate - z * se > 0 and rate >= floor:
        return "draining"
    if -rate - z * se > 0 and -rate >= floor:
        return "rising"
    return "steady"


def _median(xs):
    return statistics.median(xs) if xs else None


def _p95(xs):
    """Nearest-rank 95th percentile, the rule the evaluation uses for latency."""
    if not xs:
        return None
    s = sorted(xs)
    return s[max(0, math.ceil(0.95 * len(s)) - 1)]


def _litres(v: float, capacity: float) -> str:
    return f"{v:.2f} L" if capacity <= 5 else f"{v:.1f} L"


def _span(ms: float) -> str:
    s = round(ms / 1000)
    if s < 90:
        return f"{s} s"
    m = round(s / 60)
    return f"{m} min" if m < 90 else f"{m / 60:.1f} h"


def _cm(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _floor_cm(cal) -> float:
    return cal.tank.get("floor_distance_cm", cal.max_distance_cm)


# ------------------------------------------------------------------ outlook (forecast)
def forecast(rows, cal, settings, now_ms: int) -> dict:
    """Project the level forward at the current net depletion rate.

    A straight line is fitted to the valid readings of the last five minutes, back to
    the most recent gap (a gap resets history, as in the processor). If the slope is
    distinguishable from zero at 90 % and faster than 0.1 % of capacity per minute,
    the tank is draining or rising, and the projection gives when it reaches the bottom
    (or top) of the calibrated range, with the interval from the slope's uncertainty."""
    pts = _valid(rows)
    if not pts:
        return {"state": "insufficient", "reason": "Waiting for valid readings"}
    last_t = pts[-1][0]
    if now_ms - last_t > settings.gap_limit_ms:
        return {"state": "insufficient", "reason": f"No valid reading for {_span(now_ms - last_t)}"}
    start = len(pts) - 1
    while (start > 0 and pts[start][0] - pts[start - 1][0] <= settings.gap_limit_ms
           and last_t - pts[start - 1][0] <= FORECAST_WINDOW_MS):
        start -= 1
    pts = pts[start:]
    # fit only the current phase: a refill or a pause inside the window would bend the line
    tail = next((g for g in reversed(_segments(pts, cal.capacity_l, settings.gap_limit_ms))
                 if g["kind"] is not None), None) if len(pts) >= 10 else None
    if tail is not None and tail["t1"] - tail["t0"] >= FORECAST_MIN_SPAN_MS and tail["t0"] > pts[0][0]:
        pts = [p for p in pts if p[0] >= tail["t0"]]
    span = pts[-1][0] - pts[0][0]
    if len(pts) < FORECAST_MIN_POINTS or span < FORECAST_MIN_SPAN_MS:
        return {"state": "insufficient", "collected_ms": span,
                "reason": f"Needs {FORECAST_MIN_SPAN_MS // 1000} s of continuous valid readings"}
    fit = _fit(pts, last_t)
    if fit is None:
        return {"state": "insufficient", "reason": "Readings too sparse to fit"}
    a, b, se, sd = fit
    v_min, v_max = cal.min_volume_l, cal.max_volume_l
    rate = -b
    state = _direction(rate, se, RATE_FLOOR_SHARE * cal.capacity_l, Z90)
    v_now = min(max(a, v_min), v_max)
    out = {
        "state": state, "reason": None, "anchor_ms": last_t, "volume_now_l": v_now,
        "rate_lpm": rate, "rate_low_lpm": rate - Z90 * se, "rate_high_lpm": rate + Z90 * se,
        "window_ms": span, "points": len(pts), "noise_l": sd,
        "min_volume_l": v_min, "max_volume_l": v_max,
        "target": None, "eta_ms": None, "eta_early_ms": None, "eta_late_ms": None, "beyond_horizon": False,
    }
    if state == "draining":
        room, mid, fast, slow, target = v_now - v_min, rate, rate + Z90 * se, rate - Z90 * se, "empty"
    elif state == "rising":
        room, mid, fast, slow, target = v_max - v_now, -rate, -(rate - Z90 * se), -(rate + Z90 * se), "full"
    else:
        return out

    def at(r):
        return last_t + room / r * 60_000

    eta, early, late = at(mid), at(fast), at(slow)  # slow > 0: the interval excludes zero
    out.update(target=target, eta_ms=round(eta), eta_early_ms=round(early),
               eta_late_ms=round(late) if late - last_t <= HORIZON_MS else None,
               beyond_horizon=eta - last_t > HORIZON_MS)
    return out


# ------------------------------------------------------------------ node checks
def _check(cid, name, status, value, advice=None):
    return {"id": cid, "name": name, "status": status, "value": value, "advice": advice}


def node_checks(rows, cal, settings, now_ms: int, *, last_received_ms=None,
                processing_state=None, window_fill: int = 0) -> list[dict]:
    """Plain-language health checks over the last two minutes, each with a
    recommendation when it needs attention. Status: ok | attention | waiting."""
    recent = [r for r in rows if r["received_at_ms"] >= now_ms - CHECK_WINDOW_MS]
    interval_ms = settings.interval_s * 1000
    floor = _floor_cm(cal)
    checks = []

    # link: is the node reporting, and how late do readings arrive?
    if last_received_ms is None:
        checks.append(_check("link", "Link", "waiting", "Waiting for the first reading"))
    elif now_ms - last_received_ms > settings.stale_after_ms:
        checks.append(_check("link", "Link", "attention", f"Nothing for {_span(now_ms - last_received_ms)}",
                             "Check the node's power and its USB cable or Wi-Fi. The bridge reconnects "
                             "by itself once the port is back."))
    else:
        delays = [r["received_at_ms"] - r["acquired_at_ms"] for r in recent]
        med, p95 = _median(delays), _p95(delays)
        if p95 is not None and p95 > 2000:
            checks.append(_check("link", "Link", "attention", f"{p95 / 1000:.1f} s delivery delay (p95)",
                                 "Readings reach the server late. Check the network or the bridge: "
                                 "delivery delay adds directly to alert latency."))
        else:
            checks.append(_check("link", "Link", "ok",
                                 "Live" if med is None else f"{med:.0f} ms delay, p95 {p95:.0f} ms"))

    # cadence: one reading per interval, none missed
    ts = sorted(r["acquired_at_ms"] for r in recent)
    gaps = [b - a for a, b in zip(ts, ts[1:])]
    if len(gaps) < 4:
        checks.append(_check("cadence", "Cadence", "waiting", "Needs a few readings"))
    else:
        med = statistics.median(gaps)
        missed = sum(max(0, round(g / interval_ms) - 1) for g in gaps)
        value = f"Every {med / 1000:.2f} s · {missed} missed in {_span(CHECK_WINDOW_MS)}"
        if missed > 2 or abs(med - interval_ms) > 0.1 * interval_ms:
            checks.append(_check("cadence", "Cadence", "attention", value,
                                 f"Readings are arriving irregularly. Check the USB cable or Wi-Fi signal: "
                                 f"more than {settings.gap_intervals} missed in a row resets detection."))
        else:
            checks.append(_check("cadence", "Cadence", "ok", value))

    # echo quality: missed echoes and jumps
    n = len(recent)
    by_q = defaultdict(int)
    for r in recent:
        by_q[r["quality"]] += 1
    if n == 0:
        checks.append(_check("echo", "Echo", "waiting", "No readings in the last two minutes"))
    else:
        no_echo, spikes = by_q["sensor_error"], by_q["spike"]
        heard = 100 * (n - no_echo) / n
        if no_echo >= 0.10 * n:
            checks.append(_check("echo", "Echo", "attention", f"{no_echo} of {n} pings had no echo",
                                 "Check that the sensor is level and nothing blocks the beam. Foam and "
                                 "ripples also scatter the pulse. These samples are skipped, never counted as empty."))
        elif spikes >= 0.10 * n:
            checks.append(_check("echo", "Echo", "attention", f"{spikes} jumps in {n} readings",
                                 "The level jumps between readings: a moving surface, splashing, or something "
                                 "passing through the beam. Jumps are kept out of the volume."))
        else:
            checks.append(_check("echo", "Echo", "ok", f"{heard:.0f} % of pings answered · {spikes} jumps"))

    # aim: are the echoes coming from inside the tank?
    echoes = [r["distance_cm"] for r in recent if r["distance_cm"] is not None]
    tol = settings.range_tolerance_cm
    far = [d for d in echoes if d > cal.max_distance_cm + tol]
    near = [d for d in echoes if d < cal.min_distance_cm - tol]
    if not echoes:
        checks.append(_check("aim", "Aim", "waiting", "No echoes yet"))
    elif len(far) >= 0.5 * len(echoes):
        d = statistics.median(far)
        checks.append(_check("aim", "Aim", "attention", f"Echoes from {d:.0f} cm, past the floor",
                             f"Most echoes come from about {d:.0f} cm, beyond the tank floor at {_cm(floor)} cm. "
                             "The sensor is probably not pointing into the tank."))
    elif len(near) >= 0.5 * len(echoes):
        d = statistics.median(near)
        checks.append(_check("aim", "Aim", "attention", f"Surface {d:.1f} cm from the sensor",
                             f"The surface is closer than the calibrated top ({_cm(cal.min_distance_cm)} cm), so "
                             f"levels above {_litres(cal.max_volume_l, cal.capacity_l)} cannot be measured. Lower the level, "
                             "or recalibrate with a higher top point."))
    else:
        checks.append(_check("aim", "Aim", "ok",
                             f"Inside the calibrated range ({_cm(cal.min_distance_cm)}-{_cm(cal.max_distance_cm)} cm)"))

    # the two level sensors: resistive probe on A0 against the ultrasonic depth
    probe_len = cal.tank.get("probe_length_cm")
    raws = [r["water_raw"] for r in recent if r.get("water_raw") is not None][-10:]
    if probe_len and raws:
        raw = statistics.median(raws)
        level = [r for r in recent if r["quality"] == "valid"]
        if not level:
            checks.append(_check("probes", "Sensors agree", "waiting", f"A0 {raw:.0f}; needs a valid level"))
        else:
            depth = floor - level[-1]["distance_cm"]
            if depth >= probe_len + 0.5 and raw <= PROBE_DRY_RAW:
                checks.append(_check("probes", "Sensors agree", "attention", f"A0 dry, {depth:.1f} cm by echo",
                                     f"The ultrasonic sensor sees {depth:.1f} cm of water, but the A0 probe "
                                     f"(bottom {probe_len:g} cm) reads dry. One of them is misplaced or faulty."))
            elif depth <= 0.3 and raw >= PROBE_WET_RAW:
                checks.append(_check("probes", "Sensors agree", "attention", "A0 wet, tank empty by echo",
                                     "The A0 probe reads wet, but the ultrasonic sensor sees an empty tank. "
                                     "Check the sensor's aim and the probe's position."))
            else:
                checks.append(_check("probes", "Sensors agree", "ok", f"A0 {raw:.0f} with {depth:.1f} cm of water"))

    # detection: paused while the window refills
    if processing_state == "warming_up":
        left = max(0, settings.window_samples - window_fill)
        checks.append(_check("detection", "Detection", "waiting",
                             f"Warming up {window_fill}/{settings.window_samples}",
                             f"Detection resumes in about {_span(left * interval_ms)}, once "
                             f"{settings.window_samples} valid readings fill the window."))
    elif processing_state == "monitoring":
        checks.append(_check("detection", "Detection", "ok", "Both methods scoring every reading"))
    return checks


# ------------------------------------------------------------------ phases (session analysis)
def _merge(segs):
    out = []
    for s in segs:
        if out and out[-1]["kind"] == s["kind"] and out[-1]["t1"] == s["t0"]:
            out[-1]["t1"] = s["t1"]
        else:
            out.append(dict(s))
    return out


def _absorb_short(segs):
    """A stretch shorter than PHASE_MIN_SEGMENT_MS takes the kind of its longer
    neighbour, so the timeline shows phases, not noise. Each pass merges at least two
    segments, so this ends."""
    while True:
        for i, s in enumerate(segs):
            if s["t1"] - s["t0"] >= PHASE_MIN_SEGMENT_MS:
                continue
            near = [n for n in (segs[i - 1] if i > 0 and segs[i - 1]["t1"] == s["t0"] else None,
                                segs[i + 1] if i + 1 < len(segs) and segs[i + 1]["t0"] == s["t1"] else None) if n]
            if not near:
                continue
            s["kind"] = max(near, key=lambda n: n["t1"] - n["t0"])["kind"]
            segs = _merge(segs)
            break
        else:
            return segs


def _runs(pts, gap_limit_ms):
    """Valid points split wherever no valid reading arrived within the gap limit."""
    runs, run = [], [pts[0]]
    for p in pts[1:]:
        if p[0] - run[-1][0] > gap_limit_ms:
            runs.append(run)
            run = []
        run.append(p)
    runs.append(run)
    return runs


def _segments(pts, capacity_l, gap_limit_ms) -> list[dict]:
    """Draining / steady / rising stretches of a run of valid points (kind None where
    there is too little data to tell).

    The readings are reduced to 10 s medians. A bin's slope is the change between the
    medians 20 s either side, and its noise comes from the medians' second differences
    (a steady trend cancels out of them), so a sharp refill shows as a clear rise while
    sensor jitter stays steady."""
    floor = RATE_FLOOR_SHARE * capacity_l
    segs = []
    for run in _runs(pts, gap_limit_ms):
        r0, r1 = run[0][0], run[-1][0]
        nb = max(1, math.ceil((r1 - r0 + 1) / PHASE_BIN_MS))
        slots = [[] for _ in range(nb)]
        for t, v in run:
            slots[min(nb - 1, (t - r0) // PHASE_BIN_MS)].append(v)
        med = [statistics.median(x) if len(x) >= 3 else None for x in slots]
        d2 = [med[k + 1] - 2 * med[k] + med[k - 1] for k in range(1, nb - 1)
              if None not in (med[k - 1], med[k], med[k + 1])]
        sigma = None
        if len(d2) >= 3:
            centre = statistics.median(d2)
            sigma = 1.4826 * statistics.median(abs(x - centre) for x in d2) / math.sqrt(6)
        for k in range(nb):
            a, b = max(0, k - PHASE_HALF_BINS), min(nb - 1, k + PHASE_HALF_BINS)
            kind = None
            if sigma is not None and b > a and med[a] is not None and med[b] is not None:
                minutes = (b - a) * PHASE_BIN_MS / 60_000
                kind = _direction((med[a] - med[b]) / minutes, sigma * math.sqrt(2) / minutes, floor, PHASE_Z)
            t0, t1 = r0 + k * PHASE_BIN_MS, min(r1, r0 + (k + 1) * PHASE_BIN_MS)
            if t1 > t0:
                segs.append({"kind": kind, "t0": t0, "t1": t1})
    return _absorb_short(_merge(segs))


def phases(rows, cal, settings) -> dict:
    """Split a session into draining, steady and rising phases (see _segments).

    Runs are split at gaps, stretches under 30 s are absorbed by their neighbours, and
    each phase reports its net change from the median of the five readings at either
    end (the rule the server uses for net depletion)."""
    pts = _valid(rows)
    empty = {"segments": [], "rises": [], "summary": None}
    if len(pts) < 10:
        return empty
    segs = _segments(pts, cal.capacity_l, settings.gap_limit_ms)

    ts = [t for t, _ in pts]
    for s in segs:
        inside = [v for _, v in pts[bisect_left(ts, s["t0"]):bisect_right(ts, s["t1"])]]
        k = max(1, min(5, len(inside) // 2))
        s["v0"] = statistics.median(inside[:k]) if inside else None
        s["v1"] = statistics.median(inside[-k:]) if inside else None
        dur = s["t1"] - s["t0"]
        s["rate_lpm"] = (s["v0"] - s["v1"]) / dur * 60_000 if dur > 0 and inside else None

    known = [s for s in segs if s["kind"] is not None]
    total = sum(s["t1"] - s["t0"] for s in known)
    if not total:
        return {**empty, "segments": segs}

    def part(kind):
        ss = [s for s in known if s["kind"] == kind]
        ms = sum(s["t1"] - s["t0"] for s in ss)
        return ss, ms, ms / total

    dr, dr_ms, dr_share = part("draining")
    st, st_ms, st_share = part("steady")
    ri, ri_ms, ri_share = part("rising")
    drained = sum(s["v0"] - s["v1"] for s in dr if s["v0"] is not None)
    rises = _rises(segs, RISE_MIN_SHARE * cal.capacity_l)
    return {
        "segments": segs,
        "rises": rises,
        "summary": {
            "analysed_ms": total,
            "draining": {"ms": dr_ms, "share": dr_share, "count": len(dr), "net_depletion_l": drained,
                         "rate_lpm": drained / dr_ms * 60_000 if dr_ms else None},
            "steady": {"ms": st_ms, "share": st_share, "count": len(st),
                       "longest_ms": max((s["t1"] - s["t0"] for s in st), default=0)},
            "rising": {"ms": ri_ms, "share": ri_share, "count": len(rises),
                       "gain_l": sum(r["gain_l"] for r in rises)},
        },
    }


def _rises(segs, min_gain_l):
    """Level rises (refills): a rising phase, plus any jump in level across a short gap
    just before it. A fast refill moves the surface faster than the spike filter allows,
    so most of it can fall in a gap between valid readings."""
    rises, prev = [], None
    for s in segs:
        if s["v0"] is None:
            continue
        jump = 0.0
        if (prev is not None and prev["t1"] != s["t0"] and s["t0"] - prev["t1"] <= RISE_MAX_GAP_MS
                and s["v0"] > prev["v1"]):
            jump = s["v0"] - prev["v1"]
        rising = s["kind"] == "rising"
        gain = jump + (s["v1"] - s["v0"] if rising else 0.0)
        if gain >= min_gain_l and (rising or jump > 0):
            rises.append({"t0": prev["t1"] if jump > 0 else s["t0"], "t1": s["t1"] if rising else s["t0"],
                          "gain_l": gain})
        prev = s
    return rises


# ------------------------------------------------------------------ session digest (Insights page)
def quality_counts(rows) -> dict:
    out = {"valid": 0, "spike": 0, "out_of_range": 0, "sensor_error": 0}
    for r in rows:
        out[r["quality"]] = out.get(r["quality"], 0) + 1
    return out


def cadence(rows, settings) -> dict:
    ts = [r["acquired_at_ms"] for r in rows]
    gaps = [b - a for a, b in zip(ts, ts[1:]) if b > a]
    interval = settings.interval_s * 1000
    delays = [r["received_at_ms"] - r["acquired_at_ms"] for r in rows]
    return {
        "interval_ms": _median(gaps),
        "missed": sum(max(0, round(g / interval) - 1) for g in gaps),
        "delay_ms": _median(delays),
        "delay_p95_ms": _p95(delays),
    }


def downsample(rows, bins: int = 96) -> dict:
    """The session's volume as at most `bins` medians over equal time slices, for the
    small multiples. A slice with no valid reading stays empty (None), never zero."""
    if not rows:
        return {"t0": None, "t1": None, "v": []}
    t0, t1 = rows[0]["acquired_at_ms"], rows[-1]["acquired_at_ms"]
    width = max(1, (t1 - t0) / bins)
    slots = [[] for _ in range(bins)]
    for t, v in _valid(rows):
        slots[min(bins - 1, int((t - t0) / width))].append(v)
    return {"t0": t0, "t1": t1, "v": [statistics.median(s) if s else None for s in slots]}


def session_digest(rows, cal, settings) -> dict:
    ph = phases(rows, cal, settings)
    return {
        "series": downsample(rows),
        "quality": quality_counts(rows),
        "cadence": cadence(rows, settings),
        "phases": ph["summary"],
        "rises": ph["rises"],
    }


# ------------------------------------------------------------------ detectors side by side
def alert_events(alerts, now_ms: int | None = None) -> dict:
    """Group episodes of either method that overlap in time (same session) into events,
    and count which methods flagged each: both, Isolation Forest only, threshold only.
    Labels are never read: this compares the detectors with each other, not with truth."""
    by_session = defaultdict(list)
    for a in alerts:
        by_session[a["session_id"]].append(a)
    events = []
    for items in by_session.values():
        cur = None
        for a in sorted(items, key=lambda a: a["onset_at_ms"]):
            end = a["closed_at_ms"] if a["closed_at_ms"] is not None else (now_ms or a["onset_at_ms"])
            if cur is not None and a["onset_at_ms"] <= cur["t1"]:
                cur["t1"] = max(cur["t1"], end)
                cur["methods"].add(a["method"])
            else:
                cur = {"t0": a["onset_at_ms"], "t1": end, "methods": {a["method"]}, "session_id": a["session_id"]}
                events.append(cur)
    counts = {"both": 0, "iforest": 0, "threshold": 0}
    for e in events:
        counts["both" if len(e["methods"]) > 1 else next(iter(e["methods"]))] += 1
    return {"events": len(events), **counts}


def display_latency(alerts) -> dict:
    """F25: time from an episode's onset to its first display on a dashboard. Episodes
    nobody had on screen have no display time and are left out."""
    rows = [{"id": a["id"], "method": a["method"], "session_id": a["session_id"],
             "latency_ms": a["displayed_at_ms"] - a["onset_at_ms"]}
            for a in alerts if a.get("displayed_at_ms") is not None]
    lat = [r["latency_ms"] for r in rows]
    return {
        "points": rows,
        "n": len(rows),
        "of": len(alerts),
        "median_ms": _median(lat),
        "p95_ms": _p95(lat),
        "max_ms": max(lat) if lat else None,
        "within_target": sum(1 for x in lat if x <= LATENCY_TARGET_MS),
        "target_ms": LATENCY_TARGET_MS,
    }


def method_summary(alerts) -> dict:
    out = {}
    for m in METHODS:
        mine = [a for a in alerts if a["method"] == m]
        durations = [a["closed_at_ms"] - a["onset_at_ms"] for a in mine if a["closed_at_ms"] is not None]
        out[m] = {
            "count": len(mine),
            "open": sum(1 for a in mine if a["status"] == "open"),
            "interrupted": sum(1 for a in mine if a["status"] == "interrupted"),
            "median_duration_ms": _median(durations),
            "median_peak_rate_lpm": _median([a["peak_rate_lpm"] for a in mine if a["peak_rate_lpm"] is not None]),
        }
    return out
