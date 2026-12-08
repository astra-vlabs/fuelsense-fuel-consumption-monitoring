"""python -m nodebridge [--port COM6] [--url http://127.0.0.1:5000]

Credentials default to instance/uno_device.json (written by start.bat's setup).
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nodebridge.bridge import Api, Bridge, FatalBridgeError  # noqa: E402
from nodebridge.ports import find_uno_ports, open_port  # noqa: E402

STOP = False


def _stop(*_):
    global STOP
    STOP = True


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m nodebridge", description=__doc__.split("\n\n")[0])
    p.add_argument("--port", help="serial port (default: the Arduino found on USB, COM6 on the bench); "
                                  "emulate://uno for a software board")
    p.add_argument("--baud", type=int, default=115200)
    p.add_argument("--url", default="http://127.0.0.1:5000")
    p.add_argument("--credentials", default=str(ROOT / "instance" / "uno_device.json"),
                   help="JSON file with device_id and key (written by start.bat's setup)")
    p.add_argument("--device")
    p.add_argument("--key")
    p.add_argument("--scenario", default="demo", help="emulator only: tank scenario to play")
    p.add_argument("--speed", type=float, default=1.0, help="emulator only: time compression")
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

    if not (args.device and args.key):
        creds_file = Path(args.credentials)
        if not creds_file.exists():
            print("no device credentials: pass --device and --key, or run start.bat once", file=sys.stderr)
            return 2
        creds = json.loads(creds_file.read_text(encoding="utf-8"))
        args.device, args.key = creds["device_id"], creds["key"]

    for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", None)):
        if sig is not None:
            signal.signal(sig, _stop)

    bridge = Bridge(Api(args.url, args.device, args.key))
    port_name = args.port
    port = None
    waiting_logged = False
    try:
        while not STOP:
            if port is None:
                name = port_name or (find_uno_ports() or [None])[0]
                try:
                    if name is None:
                        raise OSError("no Arduino found on USB")
                    port = open_port(name, args.baud, scenario=args.scenario, speed=args.speed)
                    bridge.port_opened(int(time.time() * 1000))
                    print(f"connected to {name} at {args.baud} baud as device {args.device}", flush=True)
                    waiting_logged = False
                except Exception as exc:  # serial.SerialException is an OSError subclass
                    if not waiting_logged:
                        print(f"waiting for the Uno ({name or 'auto-detect'}): {exc}", flush=True)
                        waiting_logged = True
                    bridge.flush()
                    time.sleep(2)
                    continue
            try:
                raw = port.readline()
            except Exception as exc:
                print(f"lost the serial connection: {exc}", flush=True)
                try:
                    port.close()
                except Exception:
                    pass
                port = None
                bridge.flush(budget=200)
                bridge.close_session()
                continue
            if raw:
                bridge.handle_line(raw.decode("ascii", errors="replace"), int(time.time() * 1000))
            bridge.flush()
    except FatalBridgeError as exc:
        print(f"stopped: {exc}", flush=True)
        return 3
    finally:
        if port is not None:
            try:
                port.close()
            except Exception:
                pass
        bridge.flush(budget=200)
        bridge.close_session()
        s = bridge.stats
        print(f"bridge stopped: {s['sent']} sent, {s['duplicate']} duplicates, {s['no_echo']} no-echo, "
              f"{s['corrupt']} corrupt lines, {s['stale'] + s['before_boot']} stale/replayed lines ignored, "
              f"{len(bridge.queue)} unsent", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
