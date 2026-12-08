"""Frozen configuration (F32) and the on-disk store of configs, calibrations and models.

Layout under the config root::

    active.json                  {"config": "<version>", "calibration": "<version>"}
    configs/<version>.json       frozen processing settings
    calibrations/<version>.json  reference points + tank geometry
    models/<version>.joblib      Isolation Forest fitted for that config

A session records the versions that were active when it started, and its processor is
always built from those versions, so changing the active config never alters a running
or historical session.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path

from .calibration import Calibration


@dataclass(frozen=True)
class Settings:
    version: str
    interval_s: float
    gap_intervals: int
    spike_cm: float
    spike_ref_samples: int
    range_tolerance_cm: float
    window_samples: int
    short_samples: int
    gate_min_rate_lpm: float
    threshold_rate_lpm: float
    iforest_score_threshold: float
    iforest_model_file: str | None
    persistence_samples: int
    close_clear_samples: int
    raw: dict

    def persistence_for(self, method: str) -> int:
        """F20: samples a flag must hold before it counts. A config may fix a different
        number per method (episodes.persistence_by_method); otherwise all share one."""
        return int(self.raw["episodes"].get("persistence_by_method", {}).get(method, self.persistence_samples))

    @property
    def gap_tolerance_intervals(self) -> float:
        """Slack on the gap rule. Readings come on a fixed beat, so "more than three
        sampling intervals" means more than three missed beats: two missed samples give
        exactly 3 intervals, and timestamp jitter (tens of ms on the Uno's USB clock sync)
        must not tip that into a reset. Configs frozen before this existed use 0."""
        return float(self.raw["sampling"].get("gap_tolerance_intervals", 0.0))

    @property
    def gap_limit_ms(self) -> int:
        return int(round((self.gap_intervals + self.gap_tolerance_intervals) * self.interval_s * 1000))

    @property
    def stale_after_ms(self) -> int:
        # section 6: stale when no reading for more than three sampling intervals (wall clock)
        return int(round(self.gap_intervals * self.interval_s * 1000))

    @classmethod
    def from_dict(cls, d: dict) -> "Settings":
        return cls(
            version=d["version"],
            interval_s=float(d["sampling"]["interval_s"]),
            gap_intervals=int(d["sampling"]["gap_intervals"]),
            spike_cm=float(d["quality"]["spike_cm"]),
            spike_ref_samples=int(d["quality"]["spike_ref_samples"]),
            range_tolerance_cm=float(d["quality"]["range_tolerance_cm"]),
            window_samples=int(d["features"]["window_samples"]),
            short_samples=int(d["features"]["short_samples"]),
            gate_min_rate_lpm=float(d["gate"]["min_trailing_rate_lpm"]),
            threshold_rate_lpm=float(d["threshold"]["rate_lpm"]),
            iforest_score_threshold=float(d["iforest"]["score_threshold"]),
            iforest_model_file=d["iforest"].get("model_file"),
            persistence_samples=int(d["episodes"]["persistence_samples"]),
            close_clear_samples=int(d["episodes"]["close_clear_samples"]),
            raw=d,
        )

    def with_thresholds(self, *, threshold_rate_lpm=None, iforest_score_threshold=None,
                        iforest_persistence=None) -> "Settings":
        """Copy with different detector settings; used only while tuning on validation."""
        raw = json.loads(json.dumps(self.raw))
        if threshold_rate_lpm is not None:
            raw["threshold"]["rate_lpm"] = threshold_rate_lpm
        if iforest_score_threshold is not None:
            raw["iforest"]["score_threshold"] = iforest_score_threshold
        if iforest_persistence is not None:
            raw["episodes"].setdefault("persistence_by_method", {})["iforest"] = iforest_persistence
        return Settings.from_dict(raw)


class ConfigStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._lock = threading.Lock()
        self._settings: dict[str, Settings] = {}
        self._calibrations: dict[str, Calibration] = {}
        self._models: dict[str, object] = {}

    # --- active versions -------------------------------------------------
    def active(self) -> tuple[str, str]:
        data = json.loads((self.root / "active.json").read_text(encoding="utf-8"))
        return data["config"], data["calibration"]

    def set_active(self, config_version: str, calibration_version: str) -> None:
        self.settings(config_version)
        self.calibration(calibration_version)
        (self.root / "active.json").write_text(
            json.dumps({"config": config_version, "calibration": calibration_version}, indent=2) + "\n",
            encoding="utf-8",
        )

    # --- loading -----------------------------------------------------------
    def settings(self, version: str) -> Settings:
        with self._lock:
            if version not in self._settings:
                path = self.root / "configs" / f"{version}.json"
                self._settings[version] = Settings.from_dict(json.loads(path.read_text(encoding="utf-8")))
            return self._settings[version]

    def calibration(self, version: str) -> Calibration:
        with self._lock:
            if version not in self._calibrations:
                path = self.root / "calibrations" / f"{version}.json"
                self._calibrations[version] = Calibration.from_dict(json.loads(path.read_text(encoding="utf-8")))
            return self._calibrations[version]

    def model(self, version: str):
        """The fitted Isolation Forest for a config, or None if the config has none."""
        settings = self.settings(version)
        if not settings.iforest_model_file:
            return None
        with self._lock:
            if version not in self._models:
                import joblib

                self._models[version] = joblib.load(self.root / "models" / settings.iforest_model_file)
            return self._models[version]

    # --- writing (evaluation only) ---------------------------------------
    def write_config(self, data: dict) -> Path:
        path = self.root / "configs" / f"{data['version']}.json"
        if path.exists():
            raise FileExistsError(f"config {data['version']} is frozen and cannot be overwritten")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def write_calibration(self, data: dict) -> Path:
        path = self.root / "calibrations" / f"{data['version']}.json"
        if path.exists():
            raise FileExistsError(f"calibration {data['version']} already exists")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def write_model(self, filename: str, model) -> Path:
        import joblib

        path = self.root / "models" / filename
        if path.exists():
            raise FileExistsError(f"model {filename} already exists")
        path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(model, path)
        return path
