"""Tank physics, sensor model and experiment scenarios for the synthetic test bench.

Two tank profiles:

* ``demo-20l``: the original synthetic 20 L tank with a JSN-SR04T-class sensor (frozen
  config CFG-DEMO-1 was built from it; its random draws must stay unchanged).
* ``uno-1l``: the real bench rig on the Arduino Uno. An HC-SR04 sits 15 cm above the
  tank floor and the tank holds 1.0 L at that depth, so volume is linear in depth:
  ``volume = (15 - distance) / 15 * 1.0 L``. These are the figures of the verified
  firmware (firmware/lesley_test.ino; 9.14 cm -> 5.86 cm depth -> 39.06 % -> 0.39 L).
  CFG-UNO-1 to CFG-UNO-3 were built from it; keep it unchanged.
* ``uno-9cm``: the final bench tank. The sensor reads 9 cm when the tank is empty and the
  tank still holds 1.0 L when full: ``volume = (9 - distance) / 9 * 1.0 L``.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

TANKS = {
    "demo-20l": {
        "profile": "demo-20l",
        "name": "Demonstration tank (synthetic test bench)",
        "board": "ESP32",
        "link": "wifi",
        "capacity_l": 20.0,
        "floor_distance_cm": 56.0,  # sensor face to tank floor
        "rim_distance_cm": 22.0,  # sensor face to tank rim
        "blind_zone_cm": 20.0,
        "base_area_cm2": 560.0,
        "taper_cm2_per_cm": 5.4935,  # cross-section grows by this much per cm of height
        "outlet": "ball valve at the base",
    },
    "uno-1l": {
        "profile": "uno-1l",
        "name": "Bench tank (1 L, Arduino Uno node)",
        "board": "UNO",
        "link": "usb",
        "capacity_l": 1.0,
        "floor_distance_cm": 15.0,  # TANK_HEIGHT_CM in the verified firmware
        "rim_distance_cm": 1.0,
        "blind_zone_cm": 2.0,  # HC-SR04 minimum range
        "base_area_cm2": 1000.0 / 15.0,  # straight walls: 1.0 L over 15 cm
        "taper_cm2_per_cm": 0.0,
        "probe_length_cm": 4.0,  # sensing length of the resistive water-level module on A0 (drawing only)
        "outlet": "tap at the base",
    },
    "uno-9cm": {
        "profile": "uno-9cm",
        "name": "Bench tank (1 L, 9 cm, Arduino Uno node)",
        "board": "UNO",
        "link": "usb",
        "capacity_l": 1.0,
        "floor_distance_cm": 9.0,  # the final tank: the sensor reads 9 cm when it is empty
        "rim_distance_cm": 1.0,
        "blind_zone_cm": 2.0,  # HC-SR04 minimum range
        "base_area_cm2": 1000.0 / 9.0,  # straight walls: 1.0 L over 9 cm
        "taper_cm2_per_cm": 0.0,
        "probe_length_cm": 4.0,
        "outlet": "tap at the base",
    },
}
TANK = TANKS["demo-20l"]  # backwards-compatible default

REFERENCE_VOLUMES_L = {
    "demo-20l": [2.0, 4.0, 6.0, 8.0, 10.0, 12.0, 14.0, 16.0, 18.0, 20.0],
    # ten reference volumes up to 85 %: above that the surface is inside the HC-SR04's range limit
    "uno-1l": [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.85],
    # 9 cm tank: 2.25 cm from the sensor (just past its 2 cm blind zone) is 0.75 L
    "uno-9cm": [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.65, 0.7, 0.75],
}

# Scenario parameters per tank (flows in L/min; positive = outflow).
SCENARIOS = {
    "demo-20l": {
        "start": (17.5, 19.8), "refill_start": (9.0, 12.0), "min_volume": 0.5,
        "normal_long": (0.45, 0.65), "normal": (0.35, 0.65), "excessive": (2.2, 3.6), "refill": (18.0, 26.0),
    },
    "uno-1l": {
        "start": (0.70, 0.82), "refill_start": (0.45, 0.55), "min_volume": 0.02,
        "normal_long": (0.0225, 0.0325), "normal": (0.0175, 0.0325), "excessive": (0.11, 0.18), "refill": (0.9, 1.3),
    },
    # same tap and flows as uno-1l; starting levels kept under the 0.75 L calibrated top
    "uno-9cm": {
        "start": (0.62, 0.72), "refill_start": (0.28, 0.36), "min_volume": 0.02,
        "normal_long": (0.0225, 0.0325), "normal": (0.0175, 0.0325), "excessive": (0.11, 0.18), "refill": (0.9, 1.3),
    },
}


def get_tank(tank) -> dict:
    return TANKS[tank] if isinstance(tank, str) else tank


def volume_at_height(h_cm: float, tank=TANK) -> float:
    tank = get_tank(tank)
    a0, k = tank["base_area_cm2"], tank["taper_cm2_per_cm"]
    return (a0 * h_cm + k * h_cm * h_cm / 2.0) / 1000.0


def height_for_volume(v_l: float, tank=TANK) -> float:
    tank = get_tank(tank)
    a0, k = tank["base_area_cm2"], tank["taper_cm2_per_cm"]
    v_l = max(v_l, 0.0)
    if k == 0:
        return 1000.0 * v_l / a0
    return (-a0 + math.sqrt(a0 * a0 + 2.0 * k * 1000.0 * v_l)) / k


def true_distance(v_l: float, tank=TANK) -> float:
    tank = get_tank(tank)
    return tank["floor_distance_cm"] - height_for_volume(v_l, tank)


@dataclass
class SensorModel:
    noise_cm: float = 0.12
    timeout_p: float = 0.008
    spike_p: float = 0.004
    spike_cm: tuple = (4.0, 15.0)
    decimals: int = 1
    min_cm: float | None = None  # shortest distance the sensor can report

    def read(self, true_d: float, rng: random.Random) -> tuple[float | None, str]:
        if rng.random() < self.timeout_p:
            return None, "timeout"
        d = true_d + rng.gauss(0.0, self.noise_cm)
        if rng.random() < self.spike_p:
            d += rng.choice([-1, 1]) * rng.uniform(*self.spike_cm)  # multipath echo
        if self.min_cm is not None:
            d = max(d, self.min_cm)
        return round(d, self.decimals), "ok"


def sensor_for(tank) -> SensorModel:
    """JSN-SR04T on the demo tank; HC-SR04 on the Uno rig (reported to 0.001 cm, more
    dropouts in a small tank, never below its 2 cm minimum range)."""
    if get_tank(tank)["profile"].startswith("uno"):
        return SensorModel(noise_cm=0.15, timeout_p=0.02, spike_p=0.004, spike_cm=(3.0, 8.0),
                           decimals=3, min_cm=2.0)
    return SensorModel()


def calibration_reference(rng: random.Random, sensor: SensorModel | None = None, tank=TANK) -> list[dict]:
    """Ten reference volumes, three readings each.

    The demo tank simulates readings poured from graduated vessels. The Uno rig uses the
    exact verified firmware geometry, so the server's volumes equal the firmware's.
    """
    tank = get_tank(tank)
    profile = tank["profile"]
    ref = []
    for v in REFERENCE_VOLUMES_L[profile]:
        if profile.startswith("uno"):
            d = round(true_distance(v, tank), 4)
            ref.append({"volume_l": v, "readings_cm": [d, d, d]})
            continue
        sensor = sensor or SensorModel(timeout_p=0.0, spike_p=0.0)
        readings = []
        while len(readings) < 3:
            d, status = sensor.read(true_distance(v, tank), rng)
            if status == "ok":
                readings.append(d)
        ref.append({"volume_l": v, "readings_cm": readings})
    return ref


@dataclass
class Segment:
    kind: str  # idle | normal_discharge | excessive_discharge | refill | dropout
    duration_s: int
    flow_lpm: float = 0.0  # positive = outflow


@dataclass
class SimulatedSession:
    name: str
    start_ms: int
    start_volume_l: float
    segments: list[Segment]
    records: list[dict] = field(default_factory=list)  # what the node sends
    reference_events: list[dict] = field(default_factory=list)  # evaluation-only ground truth
    truth: list[tuple[int, float]] = field(default_factory=list)  # (ms, true volume)


def build_scenario(kind: str, rng: random.Random, tank=TANK) -> tuple[float, list[Segment]]:
    """Return (start volume, segments) for a scenario."""
    p = SCENARIOS[get_tank(tank)["profile"]]
    segs: list[Segment] = []

    def idle():
        segs.append(Segment("idle", rng.randint(20, 60)))

    def normal(long=False):
        # the long interval withdraws > 20% of capacity, as the consumption criterion needs
        if long:
            segs.append(Segment("normal_discharge", rng.randint(560, 680), rng.uniform(*p["normal_long"])))
        else:
            segs.append(Segment("normal_discharge", rng.randint(60, 180), rng.uniform(*p["normal"])))

    def excessive():
        segs.append(Segment("excessive_discharge", rng.randint(25, 50), rng.uniform(*p["excessive"])))

    start = rng.uniform(*p["start"])
    if kind == "normal":
        idle(); normal(long=True); idle(); normal(); idle()
    elif kind == "excessive":
        idle(); normal(); excessive(); normal(); idle(); excessive(); normal(); idle()
    elif kind == "refill":
        start = rng.uniform(*p["refill_start"])
        idle(); normal(); segs.append(Segment("refill", rng.randint(10, 16), -rng.uniform(*p["refill"])))
        idle(); normal(); excessive(); normal(); idle()
    elif kind == "dropout":
        idle(); normal(); segs.append(Segment("dropout", rng.randint(6, 15), 0.0)); normal()
        excessive(); idle(); normal(); idle()
    elif kind == "demo":
        idle(); normal(); excessive(); normal(); idle(); normal(); excessive(); idle()
    else:
        raise ValueError(f"unknown scenario {kind!r}")
    return start, segs


def simulate(name: str, kind: str, start_ms: int, seed: int,
             sensor: SensorModel | None = None, interval_ms: int = 1000, tank=TANK) -> SimulatedSession:
    tank = get_tank(tank)
    rng = random.Random(seed)
    sensor = sensor or sensor_for(tank)
    start_v, segments = build_scenario(kind, rng, tank)
    min_v = SCENARIOS[tank["profile"]]["min_volume"]
    sess = SimulatedSession(name, start_ms, start_v, segments)
    v = start_v
    sample = 0
    t = start_ms
    for seg in segments:
        seg_start = t
        v_start = v
        for _ in range(seg.duration_s * 1000 // interval_ms):
            v = min(tank["capacity_l"], max(min_v, v - seg.flow_lpm * interval_ms / 60000.0))
            t += interval_ms
            sess.truth.append((t, v))
            if seg.kind == "dropout":
                continue  # node offline: nothing is sampled or sent
            sample += 1
            jitter = rng.randint(-15, 15)
            d, status = sensor.read(true_distance(v, tank), rng)
            sess.records.append({
                "sample_id": sample,
                "acquired_at_ms": t + jitter,
                "distance_cm": d,
                "sensor_status": status,
            })
        if seg.kind != "idle":
            sess.reference_events.append({
                "event_type": seg.kind,
                "start_ms": seg_start,
                "end_ms": t,
                "reference_quantity_l": round(v_start - v, 4),
            })
    # independent volume checks at a few instants (graduated-vessel verification)
    for frac in (0.1, 0.35, 0.6, 0.85):
        tm, tv = sess.truth[int(frac * (len(sess.truth) - 1))]
        sess.reference_events.append({
            "event_type": "volume_check", "start_ms": tm, "end_ms": tm,
            "reference_quantity_l": round(tv, 4),
        })
    return sess
