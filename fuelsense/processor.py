"""Online, causal processing of one session's readings (blueprint §5.3, steps 3–9).

The live server calls :meth:`SessionProcessor.process` once per stored reading; the
offline evaluation replays stored readings through the very same object (F35). Nothing
here reads reference events or alert labels: a :class:`Reading` has no field for them.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from typing import Callable, Optional

from .calibration import Calibration
from .settings import Settings

QUALITY_VALID = "valid"
QUALITY_SENSOR_ERROR = "sensor_error"
QUALITY_OUT_OF_RANGE = "out_of_range"
QUALITY_SPIKE = "spike"
QUALITIES = (QUALITY_VALID, QUALITY_SENSOR_ERROR, QUALITY_OUT_OF_RANGE, QUALITY_SPIKE)

STATE_WARMING_UP = "warming_up"
STATE_MONITORING = "monitoring"

METHOD_IFOREST = "iforest"
METHOD_THRESHOLD = "threshold"
METHODS = (METHOD_IFOREST, METHOD_THRESHOLD)

FEATURE_NAMES = ("rate_trailing_lpm", "rate_short_lpm", "rate_variability_lpm")

# A scorer maps a feature vector to an anomaly score where higher means more abnormal (F17).
Scorer = Callable[[tuple], float]


@dataclass(frozen=True)
class Reading:
    sample_id: int
    acquired_at_ms: int
    distance_cm: Optional[float]
    sensor_status: str  # "ok" | "timeout"


@dataclass
class MethodOutput:
    method: str
    score: Optional[float] = None
    raw_flag: bool = False
    gate_open: bool = False
    final_flag: bool = False
    run: int = 0  # consecutive gated flags so far (persistence progress)


@dataclass
class Episode:
    method: str
    onset_sample: int
    onset_at_ms: int
    start_volume_l: float
    last_volume_l: float
    peak_score: float
    peak_rate_lpm: float
    threshold: float
    status: str = "open"  # open | closed | interrupted
    closed_sample: Optional[int] = None
    closed_at_ms: Optional[int] = None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class EpisodeEvent:
    kind: str  # opened | updated | closed
    episode: Episode  # snapshot taken when the event was emitted


@dataclass
class StepResult:
    reading: Reading
    quality: str
    volume_l: Optional[float]
    state: str
    gap_reset: bool
    features: Optional[dict]
    outputs: dict
    events: list = field(default_factory=list)


def depletion_rate_lpm(points) -> float:
    """Least-squares slope of volume over time, negated so depletion is positive (L/min)."""
    n = len(points)
    if n < 2:
        return 0.0
    t0 = points[0][0]
    ts = [(t - t0) / 1000.0 for t, _ in points]
    vs = [v for _, v in points]
    mt = sum(ts) / n
    mv = sum(vs) / n
    sxx = sum((t - mt) ** 2 for t in ts)
    if sxx <= 0:
        return 0.0
    sxy = sum((t - mt) * (v - mv) for t, v in zip(ts, vs))
    return -(sxy / sxx) * 60.0


def window_features(window, short_samples: int) -> tuple[float, float, float]:
    """Causal features over the trailing window of valid (time_ms, volume_l) points (F16)."""
    pts = list(window)
    trailing = depletion_rate_lpm(pts)
    short = depletion_rate_lpm(pts[-short_samples:])
    sub_rates = [
        depletion_rate_lpm(pts[i : i + short_samples])
        for i in range(0, len(pts) - short_samples + 1)
    ]
    variability = statistics.pstdev(sub_rates) if len(sub_rates) > 1 else 0.0
    return (trailing, short, variability)


class _EpisodeTracker:
    """Persistence (F20) and episode open/close (F21) for one detection method."""

    def __init__(self, method: str, threshold: float, persistence: int, close_clear: int):
        self.method = method
        self.threshold = threshold
        self.persistence = persistence
        self.close_clear = close_clear
        self.run = 0
        self.clear = 0
        self.open: Optional[Episode] = None

    def update(self, sample: int, at_ms: int, volume: float, score: Optional[float],
               rate: float, gated_flag: bool) -> tuple[bool, list]:
        self.run = self.run + 1 if gated_flag else 0
        final = self.run >= self.persistence
        events = []
        if self.open is None:
            if final:
                self.open = Episode(
                    method=self.method,
                    onset_sample=sample,
                    onset_at_ms=at_ms,
                    start_volume_l=volume,
                    last_volume_l=volume,
                    peak_score=score if score is not None else 0.0,
                    peak_rate_lpm=rate,
                    threshold=self.threshold,
                )
                self.clear = 0
                events.append(EpisodeEvent("opened", replace(self.open)))
            return final, events

        ep = self.open
        ep.last_volume_l = volume
        if score is not None:
            ep.peak_score = max(ep.peak_score, score)
        ep.peak_rate_lpm = max(ep.peak_rate_lpm, rate)
        self.clear = 0 if final else self.clear + 1
        if self.clear >= self.close_clear:
            ep.status = "closed"
            ep.closed_sample = sample
            ep.closed_at_ms = at_ms
            events.append(EpisodeEvent("closed", replace(ep)))
            self.open = None
            self.clear = 0
        else:
            events.append(EpisodeEvent("updated", replace(ep)))
        return final, events

    def interrupt(self, sample: Optional[int], at_ms: Optional[int]) -> list:
        self.run = 0
        self.clear = 0
        if self.open is None:
            return []
        ep = self.open
        ep.status = "interrupted"
        ep.closed_sample = sample
        ep.closed_at_ms = at_ms
        self.open = None
        return [EpisodeEvent("closed", replace(ep))]


class SessionProcessor:
    def __init__(self, settings: Settings, calibration: Calibration, scorer: Optional[Scorer]):
        self.settings = settings
        self.calibration = calibration
        self.scorer = scorer
        self.window: deque = deque(maxlen=settings.window_samples)
        self.spike_ref: deque = deque(maxlen=settings.spike_ref_samples)
        self.last_valid_ms: Optional[int] = None
        self.last_valid_sample: Optional[int] = None
        self.last_volume_l: Optional[float] = None
        self.last_features: Optional[dict] = None
        self.last_outputs: dict = {m: MethodOutput(m) for m in METHODS}
        self.processed = 0
        self.trackers = {
            METHOD_IFOREST: _EpisodeTracker(
                METHOD_IFOREST, settings.iforest_score_threshold,
                settings.persistence_for(METHOD_IFOREST), settings.close_clear_samples),
            METHOD_THRESHOLD: _EpisodeTracker(
                METHOD_THRESHOLD, settings.threshold_rate_lpm,
                settings.persistence_for(METHOD_THRESHOLD), settings.close_clear_samples),
        }

    # --- state ---------------------------------------------------------
    @property
    def state(self) -> str:
        if len(self.window) >= self.settings.window_samples:
            return STATE_MONITORING
        return STATE_WARMING_UP

    def open_episodes(self) -> list[Episode]:
        return [replace(t.open) for t in self.trackers.values() if t.open is not None]

    # --- step 3: quality ---------------------------------------------------
    def classify(self, reading: Reading) -> str:
        s = self.settings
        d = reading.distance_cm
        if reading.sensor_status != "ok" or d is None:
            return QUALITY_SENSOR_ERROR
        if not self.calibration.in_range(d, s.range_tolerance_cm):
            return QUALITY_OUT_OF_RANGE
        # Spike rule: compare with the median of recent in-range readings. Flagged readings
        # stay in the reference, so a real level shift (e.g. a refill) is accepted after a
        # few samples, while an isolated echo glitch is rejected. A gap discards the
        # reference, since the level may have moved while nothing was measured.
        if self.spike_ref and reading.acquired_at_ms - self.spike_ref[-1][0] > s.gap_limit_ms:
            self.spike_ref.clear()
        is_spike = False
        if len(self.spike_ref) >= 3:
            ref = statistics.median(x for _, x in self.spike_ref)
            is_spike = abs(d - ref) > s.spike_cm
        self.spike_ref.append((reading.acquired_at_ms, d))
        return QUALITY_SPIKE if is_spike else QUALITY_VALID

    # --- steps 3–9 -----------------------------------------------------------
    def process(self, reading: Reading) -> StepResult:
        s = self.settings
        self.processed += 1
        quality = self.classify(reading)
        outputs = {m: MethodOutput(m) for m in METHODS}
        events: list = []
        gap_reset = False
        volume = None
        features = None

        if quality != QUALITY_VALID:
            return StepResult(reading, quality, None, self.state, False, None, outputs, events)

        # step 4: gap check (F12)
        if self.last_valid_ms is not None and reading.acquired_at_ms - self.last_valid_ms > s.gap_limit_ms:
            gap_reset = True
            events.extend(self._reset(self.last_valid_sample, self.last_valid_ms))
        self.last_valid_ms = reading.acquired_at_ms
        self.last_valid_sample = reading.sample_id

        # step 5: calibrate (F14)
        volume = self.calibration.volume(reading.distance_cm, s.range_tolerance_cm)
        self.last_volume_l = volume

        # step 6: features; wait until the window is full
        self.window.append((reading.acquired_at_ms, volume))
        if len(self.window) < s.window_samples:
            self.last_features = None
            self.last_outputs = outputs
            return StepResult(reading, quality, volume, self.state, gap_reset, None, outputs, events)

        vector = window_features(self.window, s.short_samples)
        features = dict(zip(FEATURE_NAMES, vector))
        trailing = vector[0]
        gate_open = trailing > s.gate_min_rate_lpm  # F19

        # step 7: detect
        if_score = self.scorer(vector) if self.scorer is not None else None
        raw = {
            METHOD_IFOREST: if_score is not None and if_score > s.iforest_score_threshold,
            METHOD_THRESHOLD: trailing > s.threshold_rate_lpm,
        }
        scores = {METHOD_IFOREST: if_score, METHOD_THRESHOLD: trailing}

        # steps 8–9: gate, persistence, episodes
        for method in METHODS:
            tracker = self.trackers[method]
            final, evs = tracker.update(
                reading.sample_id, reading.acquired_at_ms, volume, scores[method],
                trailing, raw[method] and gate_open,
            )
            outputs[method] = MethodOutput(
                method, scores[method], raw[method], gate_open, final, tracker.run)
            events.extend(evs)

        self.last_features = features
        self.last_outputs = outputs
        return StepResult(reading, quality, volume, self.state, gap_reset, features, outputs, events)

    def close(self) -> list:
        """Session closed: any open episode ends as interrupted at the last valid sample."""
        return self._reset(self.last_valid_sample, self.last_valid_ms)

    def _reset(self, sample, at_ms) -> list:
        events = []
        for tracker in self.trackers.values():
            events.extend(tracker.interrupt(sample, at_ms))
        self.window.clear()
        return events
