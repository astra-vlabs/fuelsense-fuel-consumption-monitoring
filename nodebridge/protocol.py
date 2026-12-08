"""The firmware's line protocol (firmware/shamwari_uno/shamwari_uno.ino).

    @FS {json}*hh    machine message; hh = XOR of every byte of {json}, two hex digits
    anything else    human-readable Serial Monitor text, ignored
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Optional, Union

PREFIX = "@FS "
_LINE = re.compile(r"^@FS (\{.*\})\*([0-9A-Fa-f]{2})\s*$")


class ProtocolError(ValueError):
    """A machine line that is corrupt or does not follow the protocol."""


@dataclass(frozen=True)
class Boot:
    firmware: str
    interval_ms: int
    tank_height_cm: Optional[float]
    tank_capacity_l: Optional[float]


@dataclass(frozen=True)
class Reading:
    seq: int
    uno_ms: int
    distance_cm: Optional[float]
    status: str  # "ok" | "timeout"
    pings: Optional[int]
    water_raw: Optional[int]
    temperature_c: Optional[float]
    humidity_pct: Optional[float]

    @property
    def valid(self) -> bool:
        return self.status == "ok" and self.distance_cm is not None


Message = Union[Boot, Reading]


def checksum(payload: str) -> int:
    value = 0
    for b in payload.encode("ascii", errors="strict"):
        value ^= b
    return value


def encode(message: dict) -> str:
    """Render a message the way the firmware does (used by the emulator and the tests)."""
    payload = json.dumps(message, separators=(",", ":"))
    return f"{PREFIX}{payload}*{checksum(payload):02X}"


def _number(value, name, lo, hi, integer=False):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProtocolError(f"{name} is not a number")
    if integer and not float(value).is_integer():
        raise ProtocolError(f"{name} is not an integer")
    if not (lo <= value <= hi):
        raise ProtocolError(f"{name}={value} outside {lo}..{hi}")
    return int(value) if integer else float(value)


def parse_line(line: str) -> Optional[Message]:
    """A Boot or Reading for a machine line, None for human text.

    Raises ProtocolError for a machine line that is corrupt (bad checksum, bad JSON,
    impossible values), so the caller can count it and move on.
    """
    line = line.strip()
    if not line.startswith(PREFIX):
        return None
    m = _LINE.match(line)
    if not m:
        raise ProtocolError("malformed machine line")
    payload, sent = m.group(1), int(m.group(2), 16)
    try:
        expected = checksum(payload)
    except UnicodeEncodeError as exc:
        raise ProtocolError("non-ASCII bytes in machine line") from exc
    if expected != sent:
        raise ProtocolError(f"checksum mismatch ({sent:02X} != {expected:02X})")
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"bad JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ProtocolError("message is not an object")

    kind = data.get("type")
    if kind == "boot":
        return Boot(
            firmware=str(data.get("fw", "unknown")),
            interval_ms=_number(data.get("interval_ms", 1000), "interval_ms", 100, 600_000, integer=True),
            tank_height_cm=_number(data.get("tank_height_cm"), "tank_height_cm", 0, 1000),
            tank_capacity_l=_number(data.get("tank_capacity_l"), "tank_capacity_l", 0, 100_000),
        )
    if kind == "reading":
        status = data.get("status")
        if status not in ("ok", "timeout"):
            raise ProtocolError(f"unknown status {status!r}")
        distance = _number(data.get("distance_cm"), "distance_cm", 0, 1000)
        if status == "ok" and distance is None:
            raise ProtocolError("status ok without a distance")
        if status == "timeout":
            distance = None  # never pass a number along with a failed reading (F3)
        seq = _number(data.get("seq"), "seq", 1, 2**32 - 1, integer=True)
        uno_ms = _number(data.get("ms"), "ms", 0, 2**32 - 1, integer=True)
        if seq is None or uno_ms is None:
            raise ProtocolError("reading without seq or ms")
        return Reading(
            seq=seq,
            uno_ms=uno_ms,
            distance_cm=distance,
            status=status,
            pings=_number(data.get("pings"), "pings", 0, 255, integer=True),
            water_raw=_number(data.get("water_raw"), "water_raw", 0, 1023, integer=True),
            temperature_c=_number(data.get("temperature_c"), "temperature_c", -40, 125),
            humidity_pct=_number(data.get("humidity_pct"), "humidity_pct", 0, 100),
        )
    raise ProtocolError(f"unknown message type {kind!r}")
