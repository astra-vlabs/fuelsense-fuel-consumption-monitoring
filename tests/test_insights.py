"""Analytics behind the Outlook, node checks, session analysis and Insights page
(app/insights.py). Presentation only: none of it feeds detection."""

import random

import pytest

from app import insights
from fuelsense.settings import ConfigStore

from .conftest import ROOT, START_MS, login

STORE = ConfigStore(ROOT / "config")
UNO_CAL, UNO_CFG = STORE.calibration("CAL-UNO-1"), STORE.settings("CFG-UNO-3")
DEMO_CAL, DEMO_CFG = STORE.calibration("CAL-DEMO-1"), STORE.settings("CFG-DEMO-1")


def series(volume_at, seconds, t0=START_MS, noise=0.0, seed=1, quality="valid", **extra):
    """One reading per second; volume_at(s) gives the true volume at second s."""
    rng = random.Random(seed)
    out = []
    for s in range(seconds):
        v = volume_at(s)
        out.append({"acquired_at_ms": t0 + s * 1000, "received_at_ms": t0 + s * 1000 + 40,
                    "distance_cm": None if v is None else 15.0 - 15.0 * v,
                    "volume_l": None if v is None else v + rng.gauss(0, noise),
                    "quality": quality, "water_raw": None, **extra})
    return out


def after(rows):
    return rows[-1]["received_at_ms"] + 500


# ------------------------------------------------------------------ forecast
def test_forecast_projects_time_to_empty_with_an_interval():
    rows = series(lambda s: 0.60 - 0.025 * s / 60, 300, noise=0.005)
    f = insights.forecast(rows, UNO_CAL, UNO_CFG, after(rows))
    assert f["state"] == "draining" and f["target"] == "empty"
    assert f["rate_lpm"] == pytest.approx(0.025, abs=0.002)
    half = (f["rate_high_lpm"] - f["rate_low_lpm"]) / 2  # 90 %: about 1.6 standard errors
    assert 0 < half < 0.002 and abs(f["rate_lpm"] - 0.025) < 3 * half
    minutes = (f["eta_ms"] - f["anchor_ms"]) / 60_000
    assert minutes == pytest.approx(f["volume_now_l"] / 0.025, rel=0.1)  # about 18 min to the bottom
    assert f["eta_early_ms"] < f["eta_ms"] < f["eta_late_ms"]


def test_forecast_is_steady_when_the_level_only_wobbles():
    rows = series(lambda s: 0.40, 300, noise=0.01)
    f = insights.forecast(rows, UNO_CAL, UNO_CFG, after(rows))
    assert f["state"] == "steady" and f["eta_ms"] is None
    assert abs(f["rate_lpm"]) < insights.RATE_FLOOR_SHARE * UNO_CAL.capacity_l


def test_forecast_rising_reports_time_to_the_calibrated_top():
    rows = series(lambda s: 0.20 + 0.05 * s / 60, 200, noise=0.003)
    f = insights.forecast(rows, UNO_CAL, UNO_CFG, after(rows))
    assert f["state"] == "rising" and f["target"] == "full"
    assert f["eta_ms"] > f["anchor_ms"]


def test_forecast_needs_recent_continuous_valid_readings():
    rows = series(lambda s: 0.60 - 0.025 * s / 60, 300, noise=0.005)
    stale = insights.forecast(rows, UNO_CAL, UNO_CFG, after(rows) + 60_000)
    assert stale["state"] == "insufficient" and "No valid reading" in stale["reason"]
    # a gap resets history: only the 15 s after it count, which is too little
    restarted = rows + series(lambda s: 0.5, 15, t0=rows[-1]["acquired_at_ms"] + 20_000)
    assert insights.forecast(restarted, UNO_CAL, UNO_CFG, after(restarted))["state"] == "insufficient"
    assert insights.forecast([], UNO_CAL, UNO_CFG, START_MS)["state"] == "insufficient"


def test_forecast_fits_only_the_current_phase():
    # two minutes steady, then draining: the rate is the draining one, not a blend
    rows = series(lambda s: 0.6 if s < 120 else 0.6 - 0.03 * (s - 120) / 60, 280, noise=0.003)
    f = insights.forecast(rows, UNO_CAL, UNO_CFG, after(rows))
    assert f["state"] == "draining"
    assert f["rate_lpm"] == pytest.approx(0.03, abs=0.004)


def test_forecast_ignores_invalid_samples_instead_of_reading_them_as_zero():
    rows = series(lambda s: 0.60 - 0.025 * s / 60, 300, noise=0.004)
    for r in rows[::7]:
        r.update(quality="sensor_error", distance_cm=None, volume_l=None)
    f = insights.forecast(rows, UNO_CAL, UNO_CFG, after(rows))
    assert f["state"] == "draining" and f["rate_lpm"] == pytest.approx(0.025, abs=0.003)


# ------------------------------------------------------------------ node checks
def by_id(checks):
    return {c["id"]: c for c in checks}


def test_node_checks_all_pass_on_a_healthy_node():
    rows = series(lambda s: 0.5, 120, noise=0.002, water_raw=460)
    c = by_id(insights.node_checks(rows, UNO_CAL, UNO_CFG, after(rows), last_received_ms=rows[-1]["received_at_ms"],
                                   processing_state="monitoring"))
    assert {k: v["status"] for k, v in c.items()} == {
        "link": "ok", "cadence": "ok", "echo": "ok", "aim": "ok", "probes": "ok", "detection": "ok"}
    assert all(v["advice"] is None for v in c.values())


def test_node_checks_spot_a_sensor_pointing_past_the_floor():
    # the bench case: the HC-SR04 aimed at the ceiling, echoes from about 176 cm
    rows = series(lambda s: None, 120, quality="out_of_range", water_raw=449)
    for r in rows:
        r["distance_cm"] = 176.7
    c = by_id(insights.node_checks(rows, UNO_CAL, UNO_CFG, after(rows), last_received_ms=rows[-1]["received_at_ms"]))
    assert c["aim"]["status"] == "attention"
    assert "177 cm" in c["aim"]["value"] and "not pointing into the tank" in c["aim"]["advice"]
    assert c["probes"]["status"] == "waiting"  # no valid level to compare the probe with


def test_node_checks_missed_echoes_and_missed_samples():
    rows = series(lambda s: 0.5, 120, noise=0.002)
    for r in rows[::4]:
        r.update(quality="sensor_error", distance_cm=None, volume_l=None)
    sparse = [r for i, r in enumerate(rows) if i % 10 not in (3, 4)]  # 24 samples never arrived
    c = by_id(insights.node_checks(sparse, UNO_CAL, UNO_CFG, after(rows), last_received_ms=rows[-1]["received_at_ms"]))
    assert c["echo"]["status"] == "attention" and "no echo" in c["echo"]["value"]
    assert c["cadence"]["status"] == "attention" and "missed" in c["cadence"]["value"]


def test_node_checks_compare_the_two_level_sensors():
    deep = series(lambda s: 0.55, 60, water_raw=12)  # 8.25 cm of water by echo, probe dry
    c = by_id(insights.node_checks(deep, UNO_CAL, UNO_CFG, after(deep), last_received_ms=deep[-1]["received_at_ms"]))
    assert c["probes"]["status"] == "attention" and "reads dry" in c["probes"]["advice"]
    wet = series(lambda s: 0.55, 60, water_raw=458)
    c = by_id(insights.node_checks(wet, UNO_CAL, UNO_CFG, after(wet), last_received_ms=wet[-1]["received_at_ms"]))
    assert c["probes"]["status"] == "ok"


def test_node_checks_stale_link_and_warm_up_countdown():
    rows = series(lambda s: 0.5, 60)
    c = by_id(insights.node_checks(rows, UNO_CAL, UNO_CFG, after(rows) + 45_000,
                                   last_received_ms=rows[-1]["received_at_ms"]))
    assert c["link"]["status"] == "attention" and c["link"]["value"].startswith("Nothing for 4")
    c = by_id(insights.node_checks(rows, UNO_CAL, UNO_CFG, after(rows), last_received_ms=rows[-1]["received_at_ms"],
                                   processing_state="warming_up", window_fill=30))
    assert c["detection"]["status"] == "waiting"
    assert f"30/{UNO_CFG.window_samples}" in c["detection"]["value"] and "resumes in about" in c["detection"]["advice"]


# ------------------------------------------------------------------ phases
def test_phases_find_draining_pause_and_a_refill_across_a_gap():
    def vol(s):
        if s < 150:
            return 15.0 - 0.5 * s / 60
        if s < 240:
            return 15.0 - 1.25
        return 17.75 - 0.5 * (s - 240) / 60  # +4.0 L, while the spike filter left a 6 s gap
    rows = [r for r in series(vol, 420, noise=0.02) if not 234 <= (r["acquired_at_ms"] - START_MS) // 1000 < 240]
    out = insights.phases(rows, DEMO_CAL, DEMO_CFG)
    kinds = [s["kind"] for s in out["segments"]]
    assert kinds == ["draining", "steady", "draining"]
    (rise,) = out["rises"]
    assert rise["gain_l"] == pytest.approx(4.0, abs=0.15)
    summary = out["summary"]
    assert summary["draining"]["net_depletion_l"] == pytest.approx(1.25 + 1.5, abs=0.2)
    assert summary["draining"]["rate_lpm"] == pytest.approx(0.5, abs=0.06)
    assert summary["rising"]["count"] == 1
    assert sum(summary[k]["share"] for k in ("draining", "steady", "rising")) == pytest.approx(1.0)


def test_phases_never_bridge_a_long_gap_or_invent_values():
    rows = series(lambda s: 10.0, 90) + series(lambda s: 10.0, 90, t0=START_MS + 600_000)
    segs = insights.phases(rows, DEMO_CAL, DEMO_CFG)["segments"]
    assert all(not (s["t0"] < START_MS + 300_000 < s["t1"]) for s in segs)
    d = insights.downsample(rows, bins=20)
    assert d["v"][10] is None and d["v"][0] == pytest.approx(10.0)


# ------------------------------------------------------------------ detectors side by side
def alert(aid, method, onset, closed, session="S", displayed=None):
    return {"id": aid, "session_id": session, "method": method, "status": "closed", "onset_at_ms": onset,
            "closed_at_ms": closed, "displayed_at_ms": displayed, "peak_rate_lpm": 2.0}


def test_alert_events_count_agreement_between_methods():
    alerts = [alert(1, "iforest", 1000, 9000), alert(2, "threshold", 2000, 20000),  # one event, both
              alert(3, "threshold", 50000, 60000),                                   # threshold only
              alert(4, "iforest", 50000, 52000, session="T")]                        # other session
    assert insights.alert_events(alerts) == {"events": 3, "both": 1, "iforest": 1, "threshold": 1}


def test_display_latency_is_measured_only_where_an_alert_was_shown():
    alerts = [alert(i, "threshold", 0, 10, displayed=d) for i, d in enumerate([400, 900, 31_000, None])]
    lat = insights.display_latency(alerts)
    assert (lat["n"], lat["of"], lat["within_target"]) == (3, 4, 2)
    assert lat["median_ms"] == 900 and lat["p95_ms"] == 31_000


# ------------------------------------------------------------------ endpoints and pages
def test_insights_endpoint_requires_sign_in(client):
    assert client.get("/api/insights").status_code == 401
    assert client.get("/insights").status_code == 302


def test_live_insights_and_pages_render(app, node, signed_in):
    node.start()
    # 20 L demo tank draining: distance grows 0.02 cm per second
    for i in range(200):
        assert node.send(i + 1, START_MS + i * 1000, 30.0 + 0.02 * i).status_code == 201
    res = signed_in.get("/api/insights")
    assert res.status_code == 200
    body = res.json
    assert body["forecast"]["state"] == "draining" and body["forecast"]["eta_ms"] > body["forecast"]["anchor_ms"]
    assert {c["id"] for c in body["checks"]} >= {"link", "cadence", "echo", "aim", "detection"}
    assert signed_in.get("/").status_code == 200
    page = signed_in.get(f"/sessions/{node.session_id}")
    assert page.status_code == 200 and b"Session analysis" in page.data
    page = signed_in.get("/insights")
    assert page.status_code == 200 and node.session_id.encode() in page.data


def test_insights_page_without_sessions(signed_in):
    assert signed_in.get("/insights").status_code == 200


def test_viewer_can_open_insights(client, node):
    node.start()
    node.send(1, START_MS, 30.0)
    login(client, "viewer", "viewer pass")
    assert client.get("/insights").status_code == 200
