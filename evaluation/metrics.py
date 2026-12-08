"""Event matching (F33) and metrics (F34)."""

from __future__ import annotations

import statistics

from fuelsense.replay import interval_depletion

MATCH_GRACE_MS = 30_000
DETECTION_EVENTS = ("excessive_discharge",)


def match_events(alerts: list[dict], events: list[dict], grace_ms: int = MATCH_GRACE_MS):
    """One-to-one matching: an alert matches an event if it begins during the event or
    within ``grace_ms`` after it ends. Unmatched alerts are false alerts.

    Returns (matches [(event, alert)], missed events, false alerts).
    """
    alerts = sorted(alerts, key=lambda a: a["onset_at_ms"])
    used: set[int] = set()
    matches, missed = [], []
    for ev in sorted(events, key=lambda e: e["start_ms"]):
        hit = None
        for i, a in enumerate(alerts):
            if i in used:
                continue
            if ev["start_ms"] <= a["onset_at_ms"] <= ev["end_ms"] + grace_ms:
                hit = i
                break
        if hit is None:
            missed.append(ev)
        else:
            used.add(hit)
            matches.append((ev, alerts[hit]))
    false_alerts = [a for i, a in enumerate(alerts) if i not in used]
    return matches, missed, false_alerts


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    vs = sorted(values)
    pos = (len(vs) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(vs) - 1)
    return vs[lo] + (vs[hi] - vs[lo]) * (pos - lo)


def normal_hours(session) -> float:
    """Session time outside anomalous reference events, in hours."""
    if not session.readings:
        return 0.0
    total = session.readings[-1].acquired_at_ms - session.readings[0].acquired_at_ms
    anomalous = sum(
        e["end_ms"] - e["start_ms"] + MATCH_GRACE_MS
        for e in session.reference_events
        if e["event_type"] in DETECTION_EVENTS
    )
    return max(total - anomalous, 0) / 3_600_000


def detection_metrics(per_session: list[tuple], method: str) -> dict:
    """``per_session`` is [(session, episodes)]; episodes are processor episode dicts."""
    tp = fp = fn = 0
    latencies = []
    hours = 0.0
    for session, episodes in per_session:
        alerts = [e for e in episodes if e["method"] == method]
        events = [e for e in session.reference_events if e["event_type"] in DETECTION_EVENTS]
        matches, missed, false_alerts = match_events(alerts, events)
        tp += len(matches)
        fn += len(missed)
        fp += len(false_alerts)
        hours += normal_hours(session)
        for ev, alert in matches:
            shown = session.displayed_at.get((method, alert["onset_sample"]))
            latencies.append(((shown if shown is not None else alert["onset_at_ms"]) - ev["start_ms"]) / 1000.0)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "events": tp + fn,
        "true_positives": tp,
        "false_alerts": fp,
        "missed": fn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "normal_hours": hours,
        "false_alerts_per_hour": fp / hours if hours > 0 else None,
        "latency_median_s": statistics.median(latencies) if latencies else None,
        "latency_p95_s": percentile(latencies, 0.95),
    }


def volume_errors(per_session: list[tuple], capacity_l: float) -> dict:
    """Mean absolute volume error at independent volume checks, as % of usable capacity."""
    errors = []
    for session, results in per_session:
        pts = [(r.reading.acquired_at_ms, r.volume_l) for r in results if r.volume_l is not None]
        for ev in session.reference_events:
            if ev["event_type"] != "volume_check":
                continue
            near = [v for t, v in pts if abs(t - ev["start_ms"]) <= 2000]
            if near:
                errors.append(abs(statistics.median(near) - ev["reference_quantity_l"]))
    mae = statistics.fmean(errors) if errors else None
    return {
        "checks": len(errors),
        "mae_l": mae,
        "mae_pct_capacity": (100.0 * mae / capacity_l) if mae is not None else None,
    }


def consumption_errors(per_session: list[tuple], capacity_l: float, min_fraction: float = 0.2) -> dict:
    """Error of consumption over normal-discharge intervals of at least 20% of capacity."""
    errors = []
    for session, results in per_session:
        pts = [(r.reading.acquired_at_ms, r.volume_l) for r in results]
        for ev in session.reference_events:
            if ev["event_type"] != "normal_discharge":
                continue
            ref = ev["reference_quantity_l"]
            if ref < min_fraction * capacity_l:
                continue
            est = interval_depletion(pts, ev["start_ms"], ev["end_ms"])
            if est is not None:
                errors.append(100.0 * abs(est["depletion_l"] - ref) / ref)
    return {
        "intervals": len(errors),
        "mean_error_pct": statistics.fmean(errors) if errors else None,
        "max_error_pct": max(errors) if errors else None,
    }
