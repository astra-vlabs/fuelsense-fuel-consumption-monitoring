"""Distance-to-volume calibration (F13, F14).

A calibration is a monotonic, piecewise-linear map from the ultrasonic distance (cm,
sensor face to liquid surface) to volume (L). It is fitted from reference volumes poured
with graduated vessels, three readings each, and is versioned so every output can name
the calibration that produced it.
"""

from __future__ import annotations

import bisect
import statistics
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Calibration:
    version: str
    distances_cm: tuple[float, ...]  # strictly increasing
    volumes_l: tuple[float, ...]  # strictly decreasing, paired with distances_cm
    capacity_l: float
    reference: tuple[dict, ...] = ()  # raw points: {"volume_l", "readings_cm": [..]}
    tank: dict = field(default_factory=dict)  # physical geometry, used for drawing only

    @property
    def min_distance_cm(self) -> float:
        return self.distances_cm[0]

    @property
    def max_distance_cm(self) -> float:
        return self.distances_cm[-1]

    @property
    def min_volume_l(self) -> float:
        return self.volumes_l[-1]

    @property
    def max_volume_l(self) -> float:
        return self.volumes_l[0]

    def in_range(self, distance_cm: float, tolerance_cm: float = 0.0) -> bool:
        return (
            self.min_distance_cm - tolerance_cm
            <= distance_cm
            <= self.max_distance_cm + tolerance_cm
        )

    def volume(self, distance_cm: float, tolerance_cm: float = 0.0) -> float | None:
        """Volume for a distance, or None outside the calibrated range.

        Readings within ``tolerance_cm`` of either end are clamped to the end value;
        anything further out is never extrapolated (F14).
        """
        if not self.in_range(distance_cm, tolerance_cm):
            return None
        d = min(max(distance_cm, self.min_distance_cm), self.max_distance_cm)
        ds, vs = self.distances_cm, self.volumes_l
        i = bisect.bisect_right(ds, d)
        if i >= len(ds):
            return vs[-1]
        if i == 0:
            return vs[0]
        d0, d1, v0, v1 = ds[i - 1], ds[i], vs[i - 1], vs[i]
        return v0 + (v1 - v0) * (d - d0) / (d1 - d0)

    def distance(self, volume_l: float) -> float | None:
        """Inverse map, used by the simulator and the tank illustration."""
        if not (self.min_volume_l <= volume_l <= self.max_volume_l):
            return None
        # volumes are decreasing, so search on the negated sequence
        neg = [-v for v in self.volumes_l]
        i = bisect.bisect_right(neg, -volume_l)
        if i >= len(neg):
            return self.distances_cm[-1]
        if i == 0:
            return self.distances_cm[0]
        v0, v1 = self.volumes_l[i - 1], self.volumes_l[i]
        d0, d1 = self.distances_cm[i - 1], self.distances_cm[i]
        return d0 + (d1 - d0) * (volume_l - v0) / (v1 - v0)

    @classmethod
    def fit(
        cls,
        version: str,
        reference: list[dict],
        capacity_l: float,
        tank: dict | None = None,
    ) -> "Calibration":
        """Fit from reference points ``[{"volume_l": v, "readings_cm": [d1, d2, d3]}, ...]``.

        Each volume's readings are averaged, then pool-adjacent-violators enforces
        distance increasing as volume falls, so the map is monotonic even when two
        neighbouring averages cross because of sensor noise.
        """
        if len(reference) < 2:
            raise ValueError("calibration needs at least two reference volumes")
        pts = sorted(
            ((float(p["volume_l"]), statistics.fmean(p["readings_cm"])) for p in reference),
            key=lambda p: -p[0],
        )
        # PAV on distances (must be non-decreasing as volume decreases)
        blocks: list[list[float]] = []  # [sum_d, count, sum_v]
        for v, d in pts:
            blocks.append([d, 1, v])
            while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] >= blocks[-1][0] / blocks[-1][1]:
                d2, n2, v2 = blocks.pop()
                blocks[-1][0] += d2
                blocks[-1][1] += n2
                blocks[-1][2] += v2
        distances = tuple(round(b[0] / b[1], 4) for b in blocks)
        volumes = tuple(round(b[2] / b[1], 4) for b in blocks)
        if len(distances) < 2:
            raise ValueError("calibration collapsed to a single point; readings do not vary with volume")
        return cls(
            version=version,
            distances_cm=distances,
            volumes_l=volumes,
            capacity_l=float(capacity_l),
            reference=tuple(reference),
            tank=dict(tank or {}),
        )

    @classmethod
    def from_dict(cls, data: dict) -> "Calibration":
        return cls.fit(
            version=data["version"],
            reference=data["reference"],
            capacity_l=data["capacity_l"],
            tank=data.get("tank"),
        )

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "capacity_l": self.capacity_l,
            "tank": self.tank,
            "reference": list(self.reference),
            "fitted": [
                {"distance_cm": d, "volume_l": v}
                for d, v in zip(self.distances_cm, self.volumes_l)
            ],
        }
