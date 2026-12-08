"""Readings from the Uno's serial lines to the device API.

Each power-up of the board ("epoch") becomes one session. Readings are queued and sent
in order; a failed send is retried later with the same sample ID (F5), which the server
de-duplicates (F9). If the server closes the session (an admin, or a restart), the
remaining readings go to a fresh session.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections import Counter, deque
from dataclasses import dataclass
from typing import Callable, Optional

from .protocol import Boot, ProtocolError, Reading, parse_line
from .timesync import ClockSync


class FatalBridgeError(RuntimeError):
    """Something retrying cannot fix (wrong device key, inactive device)."""


class Api:
    def __init__(self, url: str, device_id: str, key: str, timeout: float = 4.0):
        self.url = url.rstrip("/")
        self.headers = {"Content-Type": "application/json", "X-Device-Id": device_id, "X-Device-Key": key}
        self.timeout = timeout

    def post(self, path: str, body: dict) -> tuple[int, dict]:
        """(status, body). Raises ConnectionError when the server cannot be reached."""
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), headers=self.headers,
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:
                return res.status, json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read() or b"{}")
            except ValueError:
                return exc.code, {}
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise ConnectionError(str(exc)) from exc


@dataclass
class Pending:
    epoch: int
    payload: dict  # everything but session_id, added when sent
    reading: Reading


class Bridge:
    def __init__(self, api: Api, log: Callable[[str], None] = print, max_queue: int = 3600,
                 clock: Callable[[], float] = time.time):
        self.api = api
        self.log = log
        self.clock = clock
        self.sync = ClockSync()
        self.queue: deque[Pending] = deque()
        self.max_queue = max_queue
        self.epoch = 0
        self.sessions: dict[int, str] = {}
        self.firmware = "unknown"
        self.last_seq: Optional[int] = None
        self.last_uno_ms: Optional[int] = None
        self.boot_wait_until: Optional[int] = None
        self.stats: Counter = Counter()
        self.next_attempt = 0.0
        self.backoff = 0.5
        self.server_up: Optional[bool] = None

    # ---------------------------------------------------------------- input
    def port_opened(self, now_ms: int, boot_wait_ms: int = 6000) -> None:
        """Opening the port resets the Uno. Until its boot message arrives, the Windows
        FTDI driver can replay stale buffered text (measured on the bench: ~100-200 KB in
        the first 1.5 s), so readings are ignored until the boot message, or for at most
        ``boot_wait_ms`` in case the board does not reset on open."""
        self.boot_wait_until = now_ms + boot_wait_ms

    def handle_line(self, raw: str, received_ms: Optional[int] = None) -> None:
        received_ms = received_ms if received_ms is not None else int(self.clock() * 1000)
        try:
            msg = parse_line(raw)
        except ProtocolError as exc:
            self.stats["corrupt"] += 1
            self.log(f"  ignored a corrupt line ({exc})")
            return
        if msg is None:
            self.stats["text"] += 1
            return
        if isinstance(msg, Boot):
            self.boot_wait_until = None
            self._new_epoch(f"board started: {msg.firmware}, every {msg.interval_ms} ms")
            self.firmware = msg.firmware
            return
        if self.boot_wait_until is not None:
            if received_ms < self.boot_wait_until:
                self.stats["before_boot"] += 1
                return
            self.boot_wait_until = None  # no reset on open: take readings as they come
        self._reading(msg, received_ms)

    def _new_epoch(self, why: str) -> None:
        self.epoch += 1
        self.sync.reset()
        self.last_seq = None
        self.stats["boots"] += 1
        self.log(f"  {why}")

    def _reading(self, r: Reading, received_ms: int) -> None:
        if self.last_seq is not None and r.seq <= self.last_seq:
            if r.seq <= 3 and (self.last_uno_ms is None or r.uno_ms < self.last_uno_ms):
                self._new_epoch(f"sequence restarted ({self.last_seq} -> {r.seq}); the board was reset")
            else:  # an old line delivered again (driver replay): it was handled already
                self.stats["stale"] += 1
                return
        self.last_seq = r.seq
        self.last_uno_ms = r.uno_ms
        acquired = self.sync.acquired_at(r.uno_ms, received_ms)
        payload = {
            "sample_id": r.seq,
            "acquired_at_ms": acquired,
            "distance_cm": r.distance_cm if r.valid else None,
            "sensor_status": "ok" if r.valid else "timeout",
            "water_raw": r.water_raw,
            "temperature_c": r.temperature_c,
            "humidity_pct": r.humidity_pct,
        }
        if len(self.queue) >= self.max_queue:
            self.queue.popleft()
            self.stats["dropped"] += 1
        self.queue.append(Pending(self.epoch, payload, r))
        self.stats["valid" if r.valid else "no_echo"] += 1

    # ---------------------------------------------------------------- output
    def flush(self, now: Optional[float] = None, budget: int = 20) -> None:
        """Send queued readings in order, up to ``budget`` per call."""
        now = self.clock() if now is None else now
        if now < self.next_attempt:
            return
        try:
            while self.queue and budget > 0:
                budget -= 1
                item = self.queue[0]
                sid = self.sessions.get(item.epoch) or self._start_session(item.epoch)
                code, body = self.api.post("/api/v1/readings", {"session_id": sid, **item.payload})
                if code in (200, 201):
                    self.queue.popleft()
                    self.stats["sent" if code == 201 else "duplicate"] += 1
                    self._report(item, code, body)
                elif code in (404, 409):  # session closed or gone: same readings, new session
                    self.log(f"  session {sid} was closed by the server; starting a new one")
                    self.sessions.pop(item.epoch, None)
                elif code == 400:
                    self.queue.popleft()
                    self.stats["rejected"] += 1
                    self.log(f"  reading {item.reading.seq} rejected: {body.get('error', body)}")
                elif code == 401:
                    raise FatalBridgeError("the server refused the device key (unknown or inactive device)")
                else:
                    raise ConnectionError(f"HTTP {code}")
            self._server_state(True)
            self.backoff = 0.5
        except ConnectionError as exc:
            self._server_state(False, str(exc))
            self.next_attempt = now + self.backoff
            self.backoff = min(self.backoff * 2, 10.0)

    def _start_session(self, epoch: int) -> str:
        code, body = self.api.post("/api/v1/sessions", {"note": f"Arduino Uno ({self.firmware})"})
        if code == 401:
            raise FatalBridgeError("the server refused the device key (unknown or inactive device)")
        if code != 201:
            raise ConnectionError(f"session start failed: HTTP {code}")
        self.sessions = {epoch: body["session_id"]}  # the server closes the device's older sessions
        self.log(f"  session {body['session_id']} started (config {body.get('config_version')}, "
                 f"calibration {body.get('calibration_version')})")
        return body["session_id"]

    def _server_state(self, up: bool, why: str = "") -> None:
        if up != self.server_up:
            self.log("  server reachable" if up else f"  server unreachable ({why}); readings are queued")
        self.server_up = up

    def _report(self, item: Pending, code: int, body: dict) -> None:
        r = item.reading
        if not r.valid:
            self.log(f"  #{r.seq:>6}  no echo (stored for traceability, not shown)")
            return
        vol = body.get("volume_l")
        extra = "  ".join(x for x in (
            None if r.water_raw is None else f"water {r.water_raw}",
            None if r.temperature_c is None else f"{r.temperature_c:.1f} C",
            None if r.humidity_pct is None else f"{r.humidity_pct:.0f} %RH",
        ) if x)
        self.log(f"  #{r.seq:>6}  {r.distance_cm:7.3f} cm  {body.get('quality', 'duplicate'):<12} "
                 f"{'' if vol is None else f'{vol:5.3f} L'}  {extra}")

    # ---------------------------------------------------------------- lifecycle
    def close_session(self) -> None:
        sid = self.sessions.get(self.epoch)
        if not sid:
            return
        try:
            self.api.post(f"/api/v1/sessions/{sid}/close", {})
            self.log(f"  session {sid} closed")
        except ConnectionError:
            pass
        self.sessions.pop(self.epoch, None)
