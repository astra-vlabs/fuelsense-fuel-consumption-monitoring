"""Partition → fit → tune → freeze → test (F30–F35)."""

from __future__ import annotations

import copy
import json
import platform
import random
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from fuelsense.calibration import Calibration
from fuelsense.processor import METHOD_IFOREST, METHOD_THRESHOLD, METHODS, Reading
from fuelsense.replay import (
    IsolationForestScorer,
    cached_scorer,
    collect_episodes,
    replay,
    session_feature_vectors,
)
from fuelsense.settings import ConfigStore, Settings

from . import metrics

# Settings fixed before any data is seen. Only the two detector thresholds and the
# Isolation Forest itself are learnt; everything else is frozen as written here.
BASE_CONFIG = {
    "sampling": {"interval_s": 1.0, "gap_intervals": 3, "gap_tolerance_intervals": 0.5},
    "quality": {"spike_cm": 2.0, "spike_ref_samples": 5, "range_tolerance_cm": 0.3},
    "features": {"window_samples": 30, "short_samples": 10,
                 "names": ["rate_trailing_lpm", "rate_short_lpm", "rate_variability_lpm"]},
    "gate": {"min_trailing_rate_lpm": 0.0},
    "threshold": {"rate_lpm": 1.5},
    "iforest": {"score_threshold": 0.6, "model_file": None,
                "params": {"n_estimators": 200, "max_samples": 256, "contamination": "auto"}},
    "episodes": {"persistence_samples": 3, "close_clear_samples": 5},
}
# F20 persistence candidates tuned jointly with the Isolation Forest threshold (validation
# only). Declared before any run; ties go to the shorter, i.e. faster, persistence.
IFOREST_PERSISTENCE_GRID = (3, 5, 7, 9)


@dataclass
class SessionData:
    session_id: str
    scenario: str
    readings: list[Reading]
    reference_events: list[dict]
    displayed_at: dict = field(default_factory=dict)  # (method, onset_sample) -> ms (live DB only)

    @property
    def anomalous(self) -> bool:
        return any(e["event_type"] in metrics.DETECTION_EVENTS for e in self.reference_events)


# --- loading ------------------------------------------------------------------------
def load_db_sessions(db_path: str | Path, reference_dir: str | Path) -> tuple[list[SessionData], str]:
    """Sessions that have a reference log, read from the app database in read-only mode."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    sessions, calibrations = [], set()
    for log_path in sorted(Path(reference_dir).glob("*.json")):
        log = json.loads(log_path.read_text(encoding="utf-8"))
        row = con.execute("SELECT * FROM sessions WHERE id = ?", (log["session_id"],)).fetchone()
        if row is None:
            continue
        calibrations.add(row["calibration_version"])
        readings = [
            Reading(m["sample_id"], m["acquired_at_ms"], m["distance_cm"], m["sensor_status"])
            for m in con.execute(
                "SELECT sample_id, acquired_at_ms, distance_cm, sensor_status FROM measurements "
                "WHERE session_id = ? ORDER BY id", (row["id"],))
        ]
        shown = {
            (a["method"], a["onset_sample"]): a["displayed_at_ms"]
            for a in con.execute(
                "SELECT method, onset_sample, displayed_at_ms FROM alerts "
                "WHERE session_id = ? AND displayed_at_ms IS NOT NULL", (row["id"],))
        }
        sessions.append(SessionData(row["id"], log.get("scenario", "unknown"), readings,
                                    log["events"], shown))
    con.close()
    if len(calibrations) > 1:
        raise ValueError(f"sessions use different calibrations: {sorted(calibrations)}")
    return sessions, (calibrations.pop() if calibrations else "")


# --- partition (F30) ------------------------------------------------------------------
def partition(sessions: list[SessionData], seed: int, ratios=(0.6, 0.2, 0.2)) -> dict:
    """Whole sessions to train / validation / test, stratified by scenario. Never split."""
    rng = random.Random(seed)
    parts = {"train": [], "validation": [], "test": []}
    by_kind: dict[str, list] = {}
    for s in sorted(sessions, key=lambda s: s.session_id):
        by_kind.setdefault(s.scenario, []).append(s)
    for kind in sorted(by_kind):
        group = by_kind[kind]
        rng.shuffle(group)
        n = len(group)
        n_val = max(1, round(ratios[1] * n)) if n >= 3 else 0
        n_test = max(1, round(ratios[2] * n)) if n >= 3 else (1 if n == 2 else 0)
        n_train = n - n_val - n_test
        parts["train"] += group[:n_train]
        parts["validation"] += group[n_train:n_train + n_val]
        parts["test"] += group[n_train + n_val:]
    return parts


# --- fit (F31) ------------------------------------------------------------------------
def fit_iforest(settings: Settings, calibration: Calibration, train: list[SessionData], seed: int):
    from sklearn.ensemble import IsolationForest

    vectors = []
    for s in train:
        if not s.anomalous:  # learns only from normal training sessions
            vectors += session_feature_vectors(settings, calibration, s.readings)
    if not vectors:
        raise ValueError("no normal training sessions to fit the Isolation Forest")
    params = dict(settings.raw["iforest"]["params"])
    model = IsolationForest(random_state=seed, **params)
    model.fit([list(v) for v in vectors])
    return model, vectors


def _replay_all(settings, calibration, sessions, scorers):
    out = []
    for s in sessions:
        _, results, close_events = replay(settings, calibration, scorers.get(s.session_id), s.readings, close=True)
        out.append((s, results, collect_episodes(results, close_events)))
    return out


def _objective(m: dict):
    fah = m["false_alerts_per_hour"] if m["false_alerts_per_hour"] is not None else 0.0
    lat = m["latency_median_s"] if m["latency_median_s"] is not None else 1e9
    return (round(m["f1"], 6), -fah, -lat)


# --- tune (F31) -----------------------------------------------------------------------
def tune(settings, calibration, model, validation, train_vectors, scorers,
         persistence_grid=IFOREST_PERSISTENCE_GRID) -> tuple[dict, list]:
    rates = sorted(v[0] for v in train_vectors)
    q = lambda vs, p: vs[min(len(vs) - 1, int(p * (len(vs) - 1)))]
    rate_base = [q(rates, p) for p in (0.99, 0.995, 0.999)] + [rates[-1]]
    th_grid = sorted({round(b * m, 3) for b in rate_base for m in (1.0, 1.15, 1.3, 1.5, 1.75, 2.0, 2.5) if b * m > 0})

    base = IsolationForestScorer(model)
    train_scores = sorted(base.batch(train_vectors))
    if_grid = sorted({round(q(train_scores, p), 4) for p in (0.9, 0.95, 0.975, 0.99, 0.995, 0.998, 0.999)}
                     | {round(train_scores[-1] + d, 4) for d in (0.0, 0.01, 0.02, 0.03, 0.05, 0.08)})

    table = []
    best = {}
    trials = [(METHOD_THRESHOLD, {"threshold_rate_lpm": v}) for v in th_grid]
    trials += [(METHOD_IFOREST, {"iforest_score_threshold": v, "iforest_persistence": p})
               for p in persistence_grid for v in if_grid]
    best_obj: dict = {}
    for method, params in trials:
        trial = settings.with_thresholds(**params)
        runs = _replay_all(trial, calibration, validation, scorers)
        m = metrics.detection_metrics([(s, eps) for s, _, eps in runs], method)
        value = params.get("threshold_rate_lpm", params.get("iforest_score_threshold"))
        table.append({"method": method, "value": value, "persistence": trial.persistence_for(method),
                      **{k: m[k] for k in ("f1", "precision", "recall", "false_alerts_per_hour", "latency_median_s")}})
        # ties: shorter persistence (faster), then the more conservative threshold
        obj = _objective(m) + (-trial.persistence_for(method), value)
        if method not in best_obj or obj > best_obj[method]:
            best_obj[method] = obj
            best.update(params)
            if method == METHOD_IFOREST:
                best["iforest_score_threshold"], best["iforest_persistence"] = value, params["iforest_persistence"]
    return best, table


# --- freeze (F32) ---------------------------------------------------------------------
def library_versions() -> dict:
    import joblib
    import numpy
    import sklearn

    return {"python": platform.python_version(), "numpy": numpy.__version__,
            "scikit-learn": sklearn.__version__, "joblib": joblib.__version__}


def freeze(store: ConfigStore, version: str, calibration: Calibration, base: dict, best: dict,
           model, seed: int, parts: dict, n_vectors: int) -> Settings:
    cfg = copy.deepcopy(base)
    cfg["version"] = version
    cfg["calibration_version"] = calibration.version
    cfg["frozen_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cfg["threshold"]["rate_lpm"] = best["threshold_rate_lpm"]
    cfg["iforest"]["score_threshold"] = best["iforest_score_threshold"]
    if best.get("iforest_persistence") is not None:
        cfg["episodes"]["persistence_by_method"] = {
            "iforest": best["iforest_persistence"], "threshold": cfg["episodes"]["persistence_samples"]}
    cfg["iforest"]["model_file"] = f"{version}.joblib"
    cfg["provenance"] = {
        "random_seed": seed,
        "libraries": library_versions(),
        "partition": {k: [s.session_id for s in v] for k, v in parts.items()},
        "training_vectors": n_vectors,
    }
    store.write_model(cfg["iforest"]["model_file"], model)
    store.write_config(cfg)
    return store.settings(version)  # read back: the test phase uses only the frozen file


# --- the whole protocol ---------------------------------------------------------------
def run_pipeline(sessions: list[SessionData], calibration: Calibration, store: ConfigStore,
                 version: str, seed: int, report_dir: Path, base: dict | None = None,
                 log=print) -> dict:
    base = copy.deepcopy(base or BASE_CONFIG)
    base_settings = Settings.from_dict({"version": version + "-untuned", **base})

    parts = partition(sessions, seed)
    log(f"partition: {', '.join(f'{k}={len(v)}' for k, v in parts.items())} sessions")

    model, vectors = fit_iforest(base_settings, calibration, parts["train"], seed)
    log(f"fitted Isolation Forest on {len(vectors)} normal feature windows")

    scorers = {s.session_id: cached_scorer(base_settings, calibration, model, s.readings)
               for s in parts["validation"]}
    best, table = tune(base_settings, calibration, model, parts["validation"], vectors, scorers)
    log(f"tuned on validation: {best}")

    frozen = freeze(store, version, calibration, base, best, model, seed, parts, len(vectors))
    log(f"frozen config {version}; opening test sessions")

    frozen_model = store.model(version)
    test_scorers = {s.session_id: cached_scorer(frozen, calibration, frozen_model, s.readings)
                    for s in parts["test"]}
    runs = _replay_all(frozen, calibration, parts["test"], test_scorers)

    report = {
        "config_version": version,
        "calibration_version": calibration.version,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "partition": {k: [s.session_id for s in v] for k, v in parts.items()},
        "thresholds": best,
        "tuning": table,
        "detection": {},
        "detection_by_scenario": {},
    }
    eps = [(s, e) for s, _, e in runs]
    for method in METHODS:
        report["detection"][method] = metrics.detection_metrics(eps, method)
        for kind in sorted({s.scenario for s in parts["test"]}):
            subset = [(s, e) for s, e in eps if s.scenario == kind]
            report["detection_by_scenario"].setdefault(kind, {})[method] = metrics.detection_metrics(subset, method)
    res = [(s, r) for s, r, _ in runs]
    report["volume"] = metrics.volume_errors(res, calibration.capacity_l)
    report["consumption"] = metrics.consumption_errors(res, calibration.capacity_l)
    report["equivalence"] = equivalence_check(frozen, calibration, frozen_model, parts["test"][:1])
    report["criteria"] = criteria(report)

    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (report_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")
    log(f"report written to {report_dir}")
    return report


def equivalence_check(settings, calibration, model, sessions) -> dict:
    """Per-reading live scoring and batched offline scoring must give identical alerts."""
    checked, identical = 0, True
    for s in sessions:
        live_scorer = IsolationForestScorer(model) if model is not None else None
        _, live, live_close = replay(settings, calibration, live_scorer, s.readings, close=True)
        _, off, off_close = replay(settings, calibration, cached_scorer(settings, calibration, model, s.readings),
                                   s.readings, close=True)
        identical &= collect_episodes(live, live_close) == collect_episodes(off, off_close)
        checked += 1
    return {"sessions_checked": checked, "identical_alerts": identical}


def criteria(report: dict) -> list[dict]:
    det = report["detection"]
    rows = [
        ("Volume estimation", "MAE <= 5% of usable capacity",
         report["volume"]["mae_pct_capacity"], lambda v: v <= 5.0, "%"),
        ("Consumption estimation", "error <= 10% (withdrawals >= 20% capacity)",
         report["consumption"]["max_error_pct"], lambda v: v <= 10.0, "%"),
    ]
    for method, label in ((METHOD_IFOREST, "Isolation Forest"), (METHOD_THRESHOLD, "Threshold baseline")):
        m = det[method]
        rows += [
            (f"Event detection · {label}", "event F1 >= 0.80", m["f1"], lambda v: v >= 0.8, ""),
            (f"False alerts · {label}", "<= 2 per normal-operation hour",
             m["false_alerts_per_hour"], lambda v: v <= 2.0, "/h"),
            (f"Detection latency · {label}", "p95 <= 30 s (onset to alert; display adds live delay)",
             m["latency_p95_s"], lambda v: v <= 30.0, "s"),
        ]
    out = []
    for area, criterion, value, ok, unit in rows:
        out.append({"area": area, "criterion": criterion, "value": value, "unit": unit,
                    "met": (ok(value) if value is not None else None)})
    return out


def render_markdown(report: dict) -> str:
    def fmt(v, unit=""):
        if v is None:
            return "n/a"
        return f"{v:.3g}{unit}" if isinstance(v, float) else f"{v}{unit}"

    lines = [
        f"# Evaluation report · {report['config_version']}",
        "",
        f"Calibration `{report['calibration_version']}` · generated {report['generated_at']}",
        "",
        "## Acceptance criteria (test sessions only)",
        "",
        "| Area | Criterion | Result | Met |",
        "|---|---|---|---|",
    ]
    for c in report["criteria"]:
        met = {True: "yes", False: "**no**", None: "n/a"}[c["met"]]
        lines.append(f"| {c['area']} | {c['criterion']} | {fmt(c['value'], c['unit'])} | {met} |")
    lines += ["", "## Detection by method", "",
              "| Method | Events | TP | FP | FN | Precision | Recall | F1 | FA/h | Latency median | Latency p95 |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for method, m in report["detection"].items():
        lines.append(
            f"| {method} | {m['events']} | {m['true_positives']} | {m['false_alerts']} | {m['missed']} | "
            f"{fmt(m['precision'])} | {fmt(m['recall'])} | {fmt(m['f1'])} | {fmt(m['false_alerts_per_hour'])} | "
            f"{fmt(m['latency_median_s'], ' s')} | {fmt(m['latency_p95_s'], ' s')} |")
    lines += ["", "## Detection by scenario", ""]
    for kind, by_method in report["detection_by_scenario"].items():
        cells = " · ".join(f"{meth}: F1 {fmt(m['f1'])}, FA {m['false_alerts']}" for meth, m in by_method.items())
        lines.append(f"- **{kind}**: {cells}")
    eq = report["equivalence"]
    lines += ["", "## Equivalence", "",
              f"Live per-reading scoring vs batched offline replay on {eq['sessions_checked']} test session(s): "
              f"{'identical alerts' if eq['identical_alerts'] else '**alerts differ**'}.", "",
              "## Frozen thresholds", ""]
    for k, v in report["thresholds"].items():
        lines.append(f"- `{k}` = {v}")
    lines += ["", "## Partition", ""]
    for k, v in report["partition"].items():
        lines.append(f"- {k} ({len(v)}): {', '.join(v)}")
    return "\n".join(lines) + "\n"
