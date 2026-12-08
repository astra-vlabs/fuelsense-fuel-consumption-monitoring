"""Wall-clock acquisition times for a board that only has millis().

Every line arrives some time after it was measured (USB and OS buffering), never
before. So ``host_receive - uno_millis`` over-estimates the clock offset by that
latency, and its minimum over a recent window is the best estimate. Timestamps then
follow the Uno's own clock, so a burst of buffered lines keeps its real 1 s spacing,
and the sliding window absorbs the resonator's slow drift.
"""

from __future__ import annotations

from collections import deque


class ClockSync:
    def __init__(self, window: int = 60):
        self.offsets: deque[int] = deque(maxlen=window)
        self.last_uno_ms: int | None = None
        self.last_acquired: int | None = None

    def reset(self) -> None:
        self.offsets.clear()
        self.last_uno_ms = None
        self.last_acquired = None

    def acquired_at(self, uno_ms: int, received_ms: int) -> int:
        if self.last_uno_ms is not None and uno_ms < self.last_uno_ms:
            self.reset()  # millis() went backwards: the board restarted
        self.last_uno_ms = uno_ms
        self.offsets.append(received_ms - uno_ms)
        acquired = uno_ms + min(self.offsets)
        if self.last_acquired is not None and acquired <= self.last_acquired:
            acquired = self.last_acquired + 1  # keep acquisition times strictly increasing
        self.last_acquired = acquired
        return acquired
