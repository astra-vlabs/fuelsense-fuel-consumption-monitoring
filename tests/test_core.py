"""Unit tests of the shared processing core (fuelsense)."""

from pathlib import Path

import pytest

from fuelsense.calibration import Calibration
from fuelsense.processor import Reading, SessionProcessor
from fuelsense.settings import ConfigStore

ROOT = Path(__file__).resolve().parent.parent
STORE = ConfigStore(ROOT / "config")
CFG, CAL = "CFG-DEMO-1", "CAL-DEMO-1"  # fixed: these tests use the 20 L demo tank's volumes


@pytest.fixture
def settings():
    return STORE.settings(CFG)


@pytest.fixture
def cal():
    return STORE.calibration(CAL)


def test_calibration_is_monotonic_even_with_noisy_points():
    ref = [{"volume_l": v, "readings_cm": rs} for v, rs in [
        (2, [50.0, 50.2, 49.9]), (4, [46.0, 46.1, 46.2]), (6, [46.3, 46.4, 46.2]),  # 6 L reads "below" 4 L
        (8, [40.0, 40.1, 40.0]), (10, [36.0, 36.0, 36.1]),
    ]]
    cal = Calibration.fit("CAL-T", ref, capacity_l=10)
    assert list(cal.distances_cm) == sorted(cal.distances_cm)
    assert all(a > b for a, b in zip(cal.volumes_l, cal.volumes_l[1:]))


def test_volume_is_never_extrapolated(cal):
    assert cal.volume(cal.min_distance_cm - 5) is None
    assert cal.volume(cal.max_distance_cm + 5) is None
    mid = (cal.min_distance_cm + cal.max_distance_cm) / 2
    v = cal.volume(mid)
    assert cal.min_volume_l < v < cal.max_volume_l
    assert cal.distance(v) == pytest.approx(mid, abs=1e-6)


def _steady(proc, cal, start_ms, n, volume, rate_lpm=0.0, sample0=1):
    out = []
    for i in range(n):
        v = volume - rate_lpm * i / 60.0
        out.append(proc.process(Reading(sample0 + i, start_ms + i * 1000, round(cal.distance(v), 1), "ok")))
    return out


def test_persistence_and_close_rule(settings, cal):
    proc = SessionProcessor(settings, cal, scorer=None)  # threshold method only
    _steady(proc, cal, 0, settings.window_samples, 15.0)
    fast = _steady(proc, cal, settings.window_samples * 1000, 90, 15.0, rate_lpm=4.0, sample0=1000)
    opened = [e for r in fast for e in r.events if e.kind == "opened"]
    assert len(opened) == 1 and opened[0].episode.method == "threshold"
    # the flag must hold for `persistence_samples` before it counts
    first_flag = next(i for i, r in enumerate(fast) if r.outputs["threshold"].raw_flag)
    first_final = next(i for i, r in enumerate(fast) if r.outputs["threshold"].final_flag)
    assert first_final - first_flag == settings.persistence_samples - 1
    # ...and the episode closes after `close_clear_samples` clear valid samples
    last_v = cal.volume(fast[-1].reading.distance_cm)
    calm = _steady(proc, cal, fast[-1].reading.acquired_at_ms + 1000, 60, last_v, sample0=5000)
    closed = [e for r in calm for e in r.events if e.kind == "closed"]
    assert len(closed) == 1 and closed[0].episode.status == "closed"


def test_gate_blocks_alerts_while_the_tank_fills(settings, cal):
    proc = SessionProcessor(settings, cal, scorer=lambda v: 1.0)  # every window "abnormal"
    _steady(proc, cal, 0, settings.window_samples, 8.0)
    rising = _steady(proc, cal, 60_000, 40, 8.0, rate_lpm=-6.0, sample0=500)
    assert not any(r.outputs[m].final_flag for r in rising for m in ("iforest", "threshold"))
    assert all(not r.outputs["iforest"].gate_open for r in rising[10:])


def test_gap_resets_history_and_interrupts_episodes(settings, cal):
    proc = SessionProcessor(settings, cal, scorer=None)
    _steady(proc, cal, 0, settings.window_samples, 15.0)
    fast = _steady(proc, cal, 30_000, 40, 15.0, rate_lpm=4.0, sample0=100)
    assert proc.open_episodes()
    gap_ms = settings.gap_limit_ms + 1000
    res = proc.process(Reading(999, fast[-1].reading.acquired_at_ms + gap_ms, fast[-1].reading.distance_cm, "ok"))
    assert res.gap_reset
    assert [e.episode.status for e in res.events] == ["interrupted"]
    assert res.state == "warming_up" and not proc.open_episodes()


def test_fast_scorer_matches_scikit_learn_exactly():
    import random

    import numpy as np

    from fuelsense.replay import IsolationForestScorer

    model = STORE.model(CFG)
    rng = random.Random(3)
    X = [(rng.uniform(-3, 6), rng.uniform(-20, 40), rng.uniform(0, 15)) for _ in range(2000)]
    assert IsolationForestScorer(model).batch(X) == (-model.score_samples(np.array(X))).tolist()


def test_sensor_errors_spikes_and_out_of_range(settings, cal):
    proc = SessionProcessor(settings, cal, scorer=None)
    good = _steady(proc, cal, 0, 6, 12.0)
    assert all(r.quality == "valid" for r in good)
    d = good[-1].reading.distance_cm
    assert proc.process(Reading(50, 7000, None, "timeout")).quality == "sensor_error"
    spike = proc.process(Reading(51, 8000, d + 8.0, "ok"))
    assert spike.quality == "spike" and spike.volume_l is None
    assert proc.process(Reading(52, 9000, cal.max_distance_cm + 3.0, "ok")).quality == "out_of_range"
    assert proc.process(Reading(53, 10000, d, "ok")).quality == "valid"


def test_two_missed_samples_with_jitter_do_not_reset_but_three_do():
    """Measured on the bench Uno: across two dropped samples the gap was 2966-3015 ms."""
    import json

    from fuelsense.settings import Settings

    raw = json.loads(json.dumps(STORE.settings(CFG).raw))
    raw["sampling"]["gap_tolerance_intervals"] = 0.5
    settings = Settings.from_dict(raw)
    cal = STORE.calibration(CAL)
    assert settings.gap_limit_ms == 3500 and settings.stale_after_ms == 3000
    proc = SessionProcessor(settings, cal, scorer=None)
    d = round(cal.distance(15.0), 1)
    t = 0
    for i in range(1, 41):
        proc.process(Reading(i, t, d, "ok"))
        t += 1000
    jittered = proc.process(Reading(43, t + 2000 + 15, d, "ok"))  # samples 41, 42 lost; 3015 ms
    assert not jittered.gap_reset and proc.state == "monitoring"
    later = proc.process(Reading(47, jittered.reading.acquired_at_ms + 4000, d, "ok"))  # three lost
    assert later.gap_reset


def test_frozen_configs_keep_their_original_gap_rule():
    for version in ("CFG-DEMO-1", "CFG-UNO-1", "CFG-UNO-2"):
        assert STORE.settings(version).gap_limit_ms == 3000
