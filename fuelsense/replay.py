"""Helpers shared by the live server (state rebuild) and the offline evaluation."""

from __future__ import annotations

import statistics
import struct
from typing import Iterable, Optional

from .calibration import Calibration
from .processor import METHODS, QUALITY_VALID, Reading, SessionProcessor
from .settings import Settings


_F32 = struct.Struct("<f")


def _float32(x: float) -> float:
    return _F32.unpack(_F32.pack(x))[0]


class IsolationForestScorer:
    """Scores feature vectors with a fitted scikit-learn IsolationForest; higher means
    more abnormal (F17).

    It computes exactly ``-model.score_samples(X)`` (scikit-learn's sign is the
    opposite), walking each tree's arrays directly. scikit-learn spends ~13 ms of
    per-call overhead on a single sample; this takes well under a millisecond, which keeps
    the software share of alert latency small. The walk mirrors scikit-learn: inputs are
    cast to float32 before the split comparisons, and each tree adds
    ``decision_path_length + average_path_length - 1`` for its leaf, in tree order.
    """

    def __init__(self, model):
        from sklearn.ensemble._iforest import _average_path_length

        subsample = model._max_features != model.n_features_in_
        self.trees = []
        for tree, features, path_len, avg_len in zip(
            model.estimators_, model.estimators_features_,
            model._decision_path_lengths, model._average_path_length_per_tree,
        ):
            t = tree.tree_
            feat = t.feature.tolist()
            if subsample:
                feat = [int(features[f]) if f >= 0 else f for f in feat]
            leaf = (path_len + avg_len - 1.0).tolist()
            self.trees.append((t.children_left.tolist(), t.children_right.tolist(), feat, t.threshold.tolist(), leaf))
        self.denominator = float(len(model.estimators_) * _average_path_length([model._max_samples])[0])

    def __call__(self, vector: tuple) -> float:
        x = [_float32(v) for v in vector]
        depth = 0.0
        for left, right, feat, thr, leaf in self.trees:
            node = 0
            while left[node] != -1:
                node = left[node] if x[feat[node]] <= thr[node] else right[node]
            depth += leaf[node]
        if self.denominator == 0:
            return 1.0
        return float(2.0 ** (-(depth / self.denominator)))

    def batch(self, vectors: list[tuple]) -> list[float]:
        return [self(v) for v in vectors]


class CachedScorer:
    """Looks scores up by feature vector; falls back to the wrapped scorer on a miss.

    Features never depend on scores, so a first pass can collect every vector of a
    session, score them in one batch, and a second pass through the same processor code
    gets identical results much faster.
    """

    def __init__(self, base: Optional[IsolationForestScorer], cache: dict | None = None):
        self.base = base
        self.cache = cache or {}

    def __call__(self, vector: tuple) -> float:
        hit = self.cache.get(vector)
        if hit is None:
            hit = self.base(vector)
            self.cache[vector] = hit
        return hit


class _RecordingScorer:
    def __init__(self):
        self.vectors: list[tuple] = []

    def __call__(self, vector: tuple) -> float:
        self.vectors.append(vector)
        return 0.0


def session_feature_vectors(settings: Settings, calibration: Calibration,
                            readings: Iterable[Reading]) -> list[tuple]:
    """Every feature vector the processor would score for these readings, in order."""
    recorder = _RecordingScorer()
    proc = SessionProcessor(settings, calibration, recorder)
    for r in readings:
        proc.process(r)
    return recorder.vectors


def cached_scorer(settings: Settings, calibration: Calibration, model,
                  readings: list[Reading]) -> Optional[CachedScorer]:
    if model is None:
        return None
    base = IsolationForestScorer(model)
    vectors = session_feature_vectors(settings, calibration, readings)
    return CachedScorer(base, dict(zip(vectors, base.batch(vectors))))


def replay(settings: Settings, calibration: Calibration, scorer,
           readings: Iterable[Reading], close: bool = False):
    """Run readings through a fresh processor. Returns (processor, step results, close events)."""
    proc = SessionProcessor(settings, calibration, scorer)
    results = [proc.process(r) for r in readings]
    close_events = proc.close() if close else []
    return proc, results, close_events


def collect_episodes(results, close_events=()) -> list[dict]:
    """Final state of every episode, keyed by (method, onset_sample), in onset order."""
    episodes: dict[tuple, dict] = {}
    for res in results:
        for ev in res.events:
            ep = ev.episode
            episodes[(ep.method, ep.onset_sample)] = ep.as_dict()
    for ev in close_events:
        ep = ev.episode
        episodes[(ep.method, ep.onset_sample)] = ep.as_dict()
    return sorted(episodes.values(), key=lambda e: (e["onset_at_ms"], e["method"]))


def interval_depletion(points: list[tuple[int, Optional[float]]], start_ms: int, end_ms: int,
                       edge_samples: int = 5) -> Optional[dict]:
    """Start volume minus end volume over [start_ms, end_ms] (F15).

    ``points`` are (acquired_at_ms, volume_l or None). Each end uses the median of the
    ``edge_samples`` valid volumes nearest that edge, inside the interval, to damp noise.
    Callers label the result "consumption" only when the interval is known to contain
    normal discharge alone; otherwise it is net depletion.
    """
    inside = [(t, v) for t, v in points if v is not None and start_ms <= t <= end_ms]
    if len(inside) < 2:
        return None
    k = max(1, min(edge_samples, len(inside) // 2))
    start_v = statistics.median(v for _, v in inside[:k])
    end_v = statistics.median(v for _, v in inside[-k:])
    return {
        "start_volume_l": start_v,
        "end_volume_l": end_v,
        "depletion_l": start_v - end_v,
        "duration_s": (inside[-1][0] - inside[0][0]) / 1000.0,
        "samples": len(inside),
    }


__all__ = [
    "CachedScorer",
    "IsolationForestScorer",
    "METHODS",
    "QUALITY_VALID",
    "cached_scorer",
    "collect_episodes",
    "interval_depletion",
    "replay",
    "session_feature_vectors",
]
