"""Command line for the offline evaluation.

    python -m evaluation bootstrap            synthetic test-bench dataset -> demo config
    python -m evaluation run --version V      sessions in the app DB + reference logs -> config V
    python -m evaluation calibrate CSV ...    reference readings -> calibration file
    python -m evaluation equivalence          stored live alerts == offline replay?
"""

from __future__ import annotations

import argparse
import copy
import csv
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

from fuelsense.calibration import Calibration
from fuelsense.processor import Reading
from fuelsense.replay import IsolationForestScorer, collect_episodes, replay
from fuelsense.settings import ConfigStore

from .pipeline import BASE_CONFIG, SessionData, load_db_sessions, run_pipeline

ROOT = Path(__file__).resolve().parent.parent


def cmd_bootstrap(args) -> int:
    from testbench.tank import TANKS, calibration_reference, simulate

    tank = TANKS[args.tank]
    store = ConfigStore(args.config_dir)
    cal_path = store.root / "calibrations" / f"{args.calibration}.json"
    if not cal_path.exists():
        if args.tank == "uno-1l":
            source = ("verified firmware geometry (firmware/lesley_test.ino: 15 cm, 1.0 L, linear); "
                      "replace with a poured-reference calibration")
        elif args.tank.startswith("uno"):
            source = (f"firmware geometry (firmware/shamwari_uno: {tank['floor_distance_cm']:g} cm empty, "
                      f"{tank['capacity_l']:g} L, linear); replace with a poured-reference calibration")
        else:
            source = "synthetic test bench (testbench.tank); replace with a real rig calibration"
        store.write_calibration({
            "version": args.calibration,
            "source": source,
            "capacity_l": tank["capacity_l"],
            "tank": tank,
            "reference": calibration_reference(random.Random(args.seed), tank=tank),
        })
        print(f"wrote calibration {args.calibration}")
    calibration = store.calibration(args.calibration)

    rng = random.Random(args.seed + 1)
    kinds = {k: n * args.scale for k, n in {"normal": 8, "excessive": 8, "refill": 4, "dropout": 4}.items()}
    sessions, start = [], 1_790_000_000_000  # 2026-09-21, arbitrary fixed epoch
    for kind, n in kinds.items():
        for i in range(n):
            seed = rng.randrange(1 << 30)
            sim = simulate(f"SIM-{kind}-{i + 1:02d}", kind, start, seed, tank=tank)
            start += 3_600_000
            readings = [Reading(r["sample_id"], r["acquired_at_ms"], r["distance_cm"], r["sensor_status"])
                        for r in sim.records]
            sessions.append(SessionData(sim.name, kind, readings, sim.reference_events))
    print(f"simulated {len(sessions)} sessions, {sum(len(s.readings) for s in sessions)} readings")

    base = copy.deepcopy(BASE_CONFIG)
    if args.window_samples:
        base["features"]["window_samples"] = args.window_samples
    if args.short_samples:
        base["features"]["short_samples"] = args.short_samples
    if args.note:
        base["selection_note"] = args.note
    report = run_pipeline(sessions, calibration, store, args.version, args.seed,
                          Path(args.reports) / args.version, base=base)
    store.set_active(args.version, args.calibration)
    print(f"active config is now {args.version} with calibration {args.calibration}")
    _print_criteria(report)
    return 0


def cmd_run(args) -> int:
    store = ConfigStore(args.config_dir)
    sessions, cal_version = load_db_sessions(args.db, args.reference)
    if len(sessions) < 5:
        print(f"need at least 5 sessions with reference logs, found {len(sessions)}", file=sys.stderr)
        return 2
    calibration = store.calibration(args.calibration or cal_version)
    report = run_pipeline(sessions, calibration, store, args.version, args.seed,
                          Path(args.reports) / args.version)
    if args.activate:
        store.set_active(args.version, calibration.version)
        print(f"active config is now {args.version}")
    _print_criteria(report)
    return 0


def cmd_calibrate(args) -> int:
    """CSV with columns volume_l, reading_cm (one row per reading, three per volume)."""
    groups: dict[float, list[float]] = defaultdict(list)
    with open(args.csv, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            groups[float(row["volume_l"])].append(float(row["reading_cm"]))
    reference = [{"volume_l": v, "readings_cm": ds} for v, ds in sorted(groups.items())]
    tank = json.loads(Path(args.tank).read_text(encoding="utf-8")) if args.tank else {}
    cal = Calibration.fit(args.version, reference, args.capacity, tank)  # validates monotonicity
    store = ConfigStore(args.config_dir)
    store.write_calibration({"version": cal.version, "source": str(args.csv),
                             "capacity_l": cal.capacity_l, "tank": tank, "reference": reference})
    print(f"wrote calibration {cal.version}: {len(cal.distances_cm)} fitted points, "
          f"{cal.min_distance_cm}-{cal.max_distance_cm} cm")
    return 0


def cmd_equivalence(args) -> int:
    import sqlite3

    store = ConfigStore(args.config_dir)
    con = sqlite3.connect(Path(args.db).resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    query = "SELECT * FROM sessions" + (" WHERE id = ?" if args.session else "")
    try:
        sessions = con.execute(query, (args.session,) if args.session else ()).fetchall()
        return _check_sessions(con, store, sessions)
    finally:
        con.close()


def _check_sessions(con, store, sessions) -> int:
    failures = 0
    for sess in sessions:
        settings = store.settings(sess["config_version"])
        calibration = store.calibration(sess["calibration_version"])
        model = store.model(sess["config_version"])
        readings = [Reading(m["sample_id"], m["acquired_at_ms"], m["distance_cm"], m["sensor_status"])
                    for m in con.execute("SELECT * FROM measurements WHERE session_id = ? ORDER BY id",
                                         (sess["id"],))]
        _, results, close_events = replay(settings, calibration,
                                          IsolationForestScorer(model) if model else None, readings,
                                          close=sess["closed_at_ms"] is not None)
        offline = [(e["method"], e["onset_sample"], e["status"], e["closed_sample"])
                   for e in collect_episodes(results, close_events)]
        stored = [(a["method"], a["onset_sample"], a["status"], a["closed_sample"])
                  for a in con.execute("SELECT * FROM alerts WHERE session_id = ? ORDER BY onset_at_ms, method",
                                       (sess["id"],))]
        same = offline == stored
        failures += not same
        print(f"{sess['id']}: {len(readings)} readings, {len(stored)} live alerts, "
              f"{len(offline)} replayed -> {'identical' if same else 'DIFFERENT'}")
    return 1 if failures else 0


def _print_criteria(report: dict) -> None:
    print("\nacceptance criteria (test sessions):")
    for c in report["criteria"]:
        v = "n/a" if c["value"] is None else f"{c['value']:.3g}{c['unit']}"
        met = {True: "met", False: "NOT met", None: "n/a"}[c["met"]]
        print(f"  {c['area']:<42} {v:>10}  {met}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m evaluation")
    p.add_argument("--config-dir", default=str(ROOT / "config"))
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("bootstrap", help="build the demo config from the synthetic test bench")
    b.add_argument("--version", default="CFG-DEMO-1")
    b.add_argument("--calibration", default="CAL-DEMO-1")
    b.add_argument("--seed", type=int, default=2026)
    b.add_argument("--tank", default="demo-20l", choices=["demo-20l", "uno-1l", "uno-9cm"],
                   help="test-bench tank profile to simulate")
    b.add_argument("--scale", type=int, default=1, help="sessions per scenario x this (default 24 sessions)")
    b.add_argument("--window-samples", type=int, help="trailing feature window (default from BASE_CONFIG)")
    b.add_argument("--short-samples", type=int, help="short-rate window (default from BASE_CONFIG)")
    b.add_argument("--note", help="how the settings were chosen; stored in the frozen config")
    b.add_argument("--reports", default=str(ROOT / "reports"))
    b.set_defaults(func=cmd_bootstrap)

    r = sub.add_parser("run", help="evaluate recorded sessions and freeze a new config")
    r.add_argument("--version", required=True)
    r.add_argument("--db", default=str(ROOT / "instance" / "fuelsense.sqlite3"))
    r.add_argument("--reference", default=str(ROOT / "data" / "reference"))
    r.add_argument("--calibration")
    r.add_argument("--seed", type=int, default=2026)
    r.add_argument("--reports", default=str(ROOT / "reports"))
    r.add_argument("--activate", action="store_true")
    r.set_defaults(func=cmd_run)

    c = sub.add_parser("calibrate", help="fit a calibration from reference readings")
    c.add_argument("csv")
    c.add_argument("--version", required=True)
    c.add_argument("--capacity", type=float, required=True, help="usable capacity in litres")
    c.add_argument("--tank", help="JSON file with tank geometry (for the illustration)")
    c.set_defaults(func=cmd_calibrate)

    e = sub.add_parser("equivalence", help="compare stored live alerts with an offline replay")
    e.add_argument("--db", default=str(ROOT / "instance" / "fuelsense.sqlite3"))
    e.add_argument("--session")
    e.set_defaults(func=cmd_equivalence)

    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
