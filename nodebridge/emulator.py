"""A software Arduino Uno that speaks the firmware's serial protocol.

It drives the ``uno-9cm`` test-bench tank (testbench.tank), the final bench tank, and prints what
firmware/shamwari_uno.ino prints: the boot message, one checksummed reading per
interval, the human-readable block, silent no-echo samples (no human block) and the
occasional corrupted line. The bridge, API and dashboard can then be exercised end to
end without the board. Opened with the port name ``emulate://uno``.
"""

from __future__ import annotations

import math
import random
import time

from testbench.tank import TANKS, simulate

from .protocol import encode

FIRMWARE = "shamwari-uno 1.0.0 (emulated)"
PROBE_SATURATION_RAW = 462  # verified reading with the probe fully wetted
PROBE_LENGTH_CM = 4.0  # sensing length of a typical water-level module
TANK = "uno-9cm"  # the firmware's TANK_HEIGHT_CM = 9.0


class EmulatedUno:
    def __init__(self, scenario: str = "demo", seed: int | None = None, speed: float = 1.0,
                 corrupt_p: float = 0.003, timeout: float = 0.2):
        self.tank = TANKS[TANK]
        self.floor = self.tank["floor_distance_cm"]
        self.scenario = scenario
        self.rng = random.Random(seed)
        self.speed = max(speed, 0.01)
        self.corrupt_p = corrupt_p
        self.timeout = timeout
        self.is_open = True
        self._lines: list[str] = []
        self._boot()

    # --- pyserial-like interface used by the bridge ---------------------------------
    def readline(self) -> bytes:
        deadline = time.monotonic() + self.timeout
        while not self._lines:
            due = self._next_due - time.monotonic()
            if due > 0:
                if time.monotonic() + due > deadline:
                    time.sleep(max(0.0, deadline - time.monotonic()))
                    return b""
                time.sleep(due)
            self._emit()
        return (self._lines.pop(0) + "\r\n").encode("ascii")

    def close(self) -> None:
        self.is_open = False

    # --- the "firmware" --------------------------------------------------------------
    def _boot(self) -> None:
        self._t0 = time.monotonic()
        self._seq = 0
        sim = simulate("emulated", self.scenario, 0, self.rng.randrange(1 << 30), interval_ms=1000, tank=self.tank)
        self._records = sim.records
        self._truth = dict(sim.truth)
        self._index = 0
        self._lines = [
            "==================================",
            "   SHAMWARI / FUELSENSE UNO NODE",
            "==================================",
            encode({"type": "boot", "fw": FIRMWARE, "interval_ms": 1000, "tank_height_cm": self.floor,
                    "tank_capacity_l": 1.0, "pins": "trig=D3,echo=D4,dht11=D2,water=A0"}),
        ]
        self._next_due = self._t0 + 1.0 / self.speed

    def _emit(self) -> None:
        if self._index >= len(self._records):  # scenario finished: the tank "restarts"
            self._boot()
            return
        rec = self._records[self._index]
        self._index += 1
        self._seq += 1
        uno_ms = int(round((time.monotonic() - self._t0) * 1000 * self.speed))
        depth = None if rec["distance_cm"] is None else max(0.0, self.floor - rec["distance_cm"])
        true_depth = self.floor - (self._true_distance(rec["acquired_at_ms"]))
        water_raw = int(round(PROBE_SATURATION_RAW * min(1.0, true_depth / PROBE_LENGTH_CM) + self.rng.gauss(0, 1.5)))
        minutes = uno_ms / 60000.0
        temperature = round(28.5 + 0.3 * math.sin(minutes / 7.0) + self.rng.gauss(0, 0.05), 1)
        humidity = float(round(28 + math.sin(minutes / 11.0)))
        line = encode({
            "type": "reading", "seq": self._seq, "ms": uno_ms,
            "distance_cm": rec["distance_cm"], "status": "ok" if rec["distance_cm"] is not None else "timeout",
            "pings": 3 if rec["distance_cm"] is not None else self.rng.choice([0, 1]),
            "water_raw": max(0, min(1023, water_raw)), "temperature_c": temperature, "humidity_pct": humidity,
        })
        if self.rng.random() < self.corrupt_p:  # a garbled byte, as after a USB hiccup
            i = self.rng.randrange(5, len(line) - 4)
            line = line[:i] + ("#" if line[i] != "#" else "%") + line[i + 1:]
        self._lines.append(line)
        if depth is not None:  # the firmware stays silent for a no-echo sample
            self._lines += [
                "----------------------------------",
                f"Water Sensor Raw: {water_raw}",
                f"Temperature: {temperature:.2f} C",
                f"Humidity: {humidity:.2f} %",
            ]
            d = rec["distance_cm"]
            if d > self.floor:
                self._lines.append(f"Ultrasonic Distance: {d:.2f} cm (water level below the tank range)")
            else:  # the firmware's own arithmetic (shamwari_uno.ino printHuman)
                level = min(100.0, max(0.0, (self.floor - d) / self.floor * 100.0))
                self._lines += [
                    f"Ultrasonic Distance: {d:.2f} cm",
                    f"Water Depth: {self.floor - d:.2f} cm",
                    f"Estimated Tank Level: {level:.2f} %",
                    f"Estimated Volume: {level / 100.0 * 1.0:.2f} litres",
                ]
        self._next_due += 1.0 / self.speed

    def _true_distance(self, t_ms: int) -> float:
        from testbench.tank import true_distance

        v = self._truth.get(int(round(t_ms / 1000.0)) * 1000)  # records carry +-15 ms jitter
        if v is None:
            v = next(iter(self._truth.values()))
        return true_distance(v, self.tank)
