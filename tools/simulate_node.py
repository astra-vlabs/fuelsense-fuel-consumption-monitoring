"""Stand-in for the ESP32 node: posts test-bench readings to the live API over HTTP.

    python tools/simulate_node.py                        # demo scenario, real time
    python tools/simulate_node.py --scenario excessive --speed 5
    python tools/simulate_node.py --url http://192.168.4.2:5000 --device node-01 --key ...

It behaves like the firmware: starts a session, sends one reading per sampling interval,
retries a failed send with the same sample ID (F5), starts a new session if the server
says the session is closed, and writes the ground truth to data/reference/<session>.json
(the evaluation's reference log; the server never sees it).
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from testbench.tank import simulate  # noqa: E402


class Node:
    def __init__(self, url: str, device: str, key: str):
        self.url = url.rstrip("/")
        self.headers = {"Content-Type": "application/json", "X-Device-Id": device, "X-Device-Key": key}

    def post(self, path: str, body: dict) -> tuple[int, dict]:
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), headers=self.headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def start(self, note: str) -> dict:
        code, body = self.post("/api/v1/sessions", {"note": note})
        if code != 201:
            raise SystemExit(f"could not start a session: {code} {body}")
        return body


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="http://127.0.0.1:5000")
    p.add_argument("--device")
    p.add_argument("--key")
    p.add_argument("--scenario", default="demo", choices=["demo", "normal", "excessive", "refill", "dropout"])
    p.add_argument("--speed", type=float, default=1.0, help="time compression; 1 = real time")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--loop", action="store_true", help="start another session when one finishes")
    args = p.parse_args()

    if not (args.device and args.key):
        demo = ROOT / "instance" / "demo_device.json"
        if not demo.exists():
            raise SystemExit("pass --device and --key, or run `flask --app app demo-setup` first")
        creds = json.loads(demo.read_text(encoding="utf-8"))
        args.device, args.key = creds["device_id"], creds["key"]

    node = Node(args.url, args.device, args.key)
    rng = random.Random(args.seed)
    while True:
        run_session(node, args, rng.randrange(1 << 30))
        if not args.loop:
            return 0


def run_session(node: Node, args, seed: int) -> None:
    info = node.start(f"Simulated {args.scenario} session")
    sid = info["session_id"]
    interval = info["interval_s"]
    start_ms = info["server_time_ms"]
    # simulate the tank the session's calibration describes (the 1 L bench tank or the 20 L demo)
    from fuelsense.settings import ConfigStore

    tank = ConfigStore(ROOT / "config").calibration(info["calibration_version"]).tank.get("profile", "demo-20l")
    sim = simulate(sid, args.scenario, start_ms, seed, interval_ms=int(interval * 1000), tank=tank)
    ref = ROOT / "data" / "reference"
    ref.mkdir(parents=True, exist_ok=True)
    (ref / f"{sid}.json").write_text(json.dumps(
        {"session_id": sid, "scenario": args.scenario, "events": sim.reference_events}, indent=2), encoding="utf-8")
    print(f"session {sid}: {len(sim.records)} readings, scenario {args.scenario}, speed x{args.speed:g}")

    t0 = time.monotonic()
    for rec in sim.records:
        due = (rec["acquired_at_ms"] - start_ms) / 1000 / args.speed
        delay = due - (time.monotonic() - t0)
        if delay > 0:
            time.sleep(delay)
        body = {"session_id": sid, **rec}
        for attempt in range(5):  # retries reuse the same sample_id; the server de-duplicates
            try:
                code, res = node.post("/api/v1/readings", body)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                code, res = 0, {"error": str(exc)}
            if code in (200, 201):
                break
            if code == 409:
                print("session closed by the server; starting a new one")
                return
            if code in (400, 401, 404):
                raise SystemExit(f"reading refused: {code} {res}")
            time.sleep(0.5 * (attempt + 1))
        status = res.get("quality", res.get("status"))
        vol = res.get("volume_l")
        print(f"  #{rec['sample_id']:>5}  {rec['distance_cm'] if rec['distance_cm'] is not None else '  —  ':>6} cm"
              f"  {status:<12} {'' if vol is None else f'{vol:6.2f} L'}  {res.get('server_ms', '')} ms", flush=True)
    code, _ = node.post(f"/api/v1/sessions/{sid}/close", {})
    print(f"session {sid} finished ({code})")


if __name__ == "__main__":
    sys.exit(main())
