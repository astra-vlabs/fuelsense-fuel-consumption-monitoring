"""Over-water check: the firmware's own tank figures against the server's calibration.

    python -m nodebridge.verify [--port COM14] [--readings 10] [--timeout 120]

Put the HC-SR04 over the tank with water in it (inside the calibrated range, 2.25-9 cm
below the sensor on the final tank) and stop start.bat first: a serial port can only be
open once. The Uno prints, for each valid reading, the depth / level / volume it computed
itself. This tool converts the same reading's raw distance with the server's active
calibration and checks the two agree. Exit codes: 0 all agree, 1 a mismatch, 2 no in-tank readings in time.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nodebridge.protocol import Boot, ProtocolError, Reading, parse_line  # noqa: E402

_FIELD = re.compile(r"^(Water Depth|Estimated Tank Level|Estimated Volume):\s*([-\d.]+)")


def collect(lines, wanted: int):
    """Pair each valid machine reading with the human block the firmware prints after it.
    Yields (Reading, {"depth": cm, "level": %, "volume": L}); readings outside the tank
    (no tank figures printed) are skipped."""
    booted, pending, figures = False, None, {}
    for line in lines:
        try:
            msg = parse_line(line)
        except ProtocolError:
            continue
        if isinstance(msg, Boot):
            booted, pending = True, None
            continue
        if isinstance(msg, Reading):
            pending, figures = (msg if booted and msg.valid else None), {}
            continue
        m = _FIELD.match(line.strip())
        if pending is not None and m:
            key = {"Water Depth": "depth", "Estimated Tank Level": "level", "Estimated Volume": "volume"}[m.group(1)]
            figures[key] = float(m.group(2))
            if key == "volume":
                yield pending, figures
                pending = None
                wanted -= 1
                if wanted <= 0:
                    return


def compare(reading: Reading, fw: dict, calibration) -> dict:
    """Server figures for the reading next to the firmware's (printed to 2 decimals).
    ok is None for a reading outside the calibrated range: the firmware has no blind
    zone, but the server never reports a volume there (F14), so there is nothing to
    compare (e.g. 2.02 cm, above the 2.25 cm calibrated top of a full tank)."""
    v = calibration.volume(reading.distance_cm)
    floor = calibration.tank.get("floor_distance_cm", calibration.max_distance_cm)
    server = {
        "depth": floor - reading.distance_cm,
        "level": None if v is None else 100.0 * v / calibration.capacity_l,
        "volume": v,
    }
    ok = None if v is None else all(abs(server[k] - fw[k]) <= tol for k, tol in
                                    (("depth", 0.006), ("level", 0.06), ("volume", 0.006)))
    return {"distance": reading.distance_cm, "fw": fw, "server": server, "ok": ok}


def _serial_lines(port_name: str, timeout_s: float):
    from nodebridge.ports import open_port

    port = open_port(port_name)
    deadline = time.monotonic() + timeout_s
    try:
        while time.monotonic() < deadline:
            raw = port.readline()
            if raw:
                yield raw.decode("ascii", errors="replace")
    finally:
        port.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m nodebridge.verify", description=__doc__.split("\n\n")[0])
    p.add_argument("--port", help="default: the Arduino found on USB")
    p.add_argument("--readings", type=int, default=10)
    p.add_argument("--timeout", type=float, default=120.0, help="seconds to wait for in-tank readings")
    args = p.parse_args(argv)

    from fuelsense.settings import ConfigStore
    from nodebridge.ports import find_uno_ports

    store = ConfigStore(ROOT / "config")
    calibration = store.calibration(store.active()[1])
    port = args.port or (find_uno_ports() or [None])[0]
    if not port:
        print("No Arduino found on USB; pass --port COMx.", file=sys.stderr)
        return 2
    print(f"Reading {port} against calibration {calibration.version} "
          f"({calibration.capacity_l:g} L, floor {calibration.tank.get('floor_distance_cm')} cm)")
    print(f"{'distance':>9}  {'firmware depth/level/volume':>30}  {'server depth/level/volume':>30}  result")
    results = []
    try:
        for reading, fw in collect(_serial_lines(port, args.timeout), args.readings):
            r = compare(reading, fw, calibration)
            results.append(r)
            s = r["server"]
            srv = "outside calibration" if s["volume"] is None else \
                f"{s['depth']:.2f} cm {s['level']:.2f} % {s['volume']:.3f} L"
            result = "not compared" if r["ok"] is None else "ok" if r["ok"] else "MISMATCH"
            print(f"{r['distance']:8.3f}  {fw['depth']:8.2f} cm {fw['level']:6.2f} % {fw['volume']:5.2f} L"
                  f"   {srv:>30}  {result}")
    except OSError as exc:
        print(f"Cannot read {port}: {exc} (is start.bat or the Serial Monitor using it?)", file=sys.stderr)
        return 2
    compared = [r for r in results if r["ok"] is not None]
    if not compared:
        print(f"No in-tank readings: is the sensor over the water, {calibration.min_distance_cm:g}-"
              f"{calibration.max_distance_cm:g} cm above it?")
        return 2
    bad = [r for r in compared if not r["ok"]]
    print(f"{'PASS' if not bad else 'FAIL'}: {len(compared) - len(bad)}/{len(compared)} readings agree")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
