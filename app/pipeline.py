"""The online chain (blueprint §5.3): guard → process → store → push.

Steps 3–9 (quality … episodes) belong to ``fuelsense.SessionProcessor``; this module
owns the guard (validation, session checks, de-duplication), storage and the push. One
processor is kept in memory per open session. After a restart it is rebuilt by
replaying the session's stored readings through the same code, so the live state is
always exactly what an offline replay would produce.
"""

from __future__ import annotations

import math
import secrets
import threading
import time
from datetime import datetime

from fuelsense.processor import METHODS, Reading, SessionProcessor
from fuelsense.replay import IsolationForestScorer, cached_scorer
from fuelsense.settings import ConfigStore

from .broker import Broker
from .db import transaction

MAX_SAMPLE_ID = 2**53
MIN_EPOCH_MS = 1_500_000_000_000  # 2017
MAX_EPOCH_MS = 4_102_444_800_000  # 2100
MAX_DISTANCE_CM = 600.0  # JSN-SR04T class range


class BadInput(ValueError):
    pass


def parse_reading(payload) -> tuple[str, Reading]:
    """Validate a reading (F8). Extra keys, including any label, are ignored."""
    if not isinstance(payload, dict):
        raise BadInput("body must be a JSON object")
    missing = [k for k in ("session_id", "sample_id", "acquired_at_ms", "distance_cm", "sensor_status")
               if k not in payload]
    if missing:
        raise BadInput(f"missing field(s): {', '.join(missing)}")
    sid = payload["session_id"]
    if not isinstance(sid, str) or not (1 <= len(sid) <= 64):
        raise BadInput("session_id must be a string of 1-64 characters")
    sample = payload["sample_id"]
    if isinstance(sample, bool) or not isinstance(sample, int) or not (0 <= sample < MAX_SAMPLE_ID):
        raise BadInput("sample_id must be a non-negative integer")
    at = payload["acquired_at_ms"]
    if isinstance(at, bool) or not isinstance(at, int) or not (MIN_EPOCH_MS <= at <= MAX_EPOCH_MS):
        raise BadInput("acquired_at_ms must be an integer epoch time in milliseconds")
    status = payload["sensor_status"]
    if status not in ("ok", "timeout"):
        raise BadInput("sensor_status must be 'ok' or 'timeout'")
    d = payload["distance_cm"]
    if status == "timeout":
        if d is not None:
            raise BadInput("a timeout reading must have distance_cm = null (never 0)")
    else:
        if isinstance(d, bool) or not isinstance(d, (int, float)) or not math.isfinite(d):
            raise BadInput("distance_cm must be a number when sensor_status is 'ok'")
        if not (0 < d <= MAX_DISTANCE_CM):
            raise BadInput(f"distance_cm must be in (0, {MAX_DISTANCE_CM:g}] cm")
        d = float(d)
    return sid, Reading(sample, at, d, status)


# Optional readings from the node's other sensors (the Uno's water-level probe and DHT11).
# They are stored and shown, never fed to detection, which uses the ultrasonic level only.
AUX_FIELDS = {
    "water_raw": (0, 1023, True),
    "temperature_c": (-40.0, 125.0, False),
    "humidity_pct": (0.0, 100.0, False),
}


def parse_aux(payload: dict) -> dict:
    out = {}
    for name, (lo, hi, integer) in AUX_FIELDS.items():
        v = payload.get(name)
        if v is None:
            out[name] = None
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise BadInput(f"{name} must be a number or null")
        if integer and not float(v).is_integer():
            raise BadInput(f"{name} must be an integer")
        if not (lo <= v <= hi):
            raise BadInput(f"{name} must be between {lo:g} and {hi:g}")
        out[name] = int(v) if integer else float(v)
    return out


def new_session_id(now_ms: int) -> str:
    stamp = datetime.fromtimestamp(now_ms / 1000).strftime("%Y%m%d-%H%M%S")
    return f"S-{stamp}-{secrets.token_hex(2)}"


class Pipeline:
    def __init__(self, store: ConfigStore, broker: Broker):
        self.store = store
        self.broker = broker
        self._lock = threading.RLock()
        self._processors: dict[str, SessionProcessor] = {}

    # --- processors -------------------------------------------------------------
    def processor(self, db, sess) -> SessionProcessor:
        with self._lock:
            proc = self._processors.get(sess["id"])
            if proc is None:
                proc = self._rebuild(db, sess)
                self._processors[sess["id"]] = proc
            return proc

    def _rebuild(self, db, sess) -> SessionProcessor:
        settings = self.store.settings(sess["config_version"])
        calibration = self.store.calibration(sess["calibration_version"])
        model = self.store.model(sess["config_version"])
        readings = [
            Reading(r["sample_id"], r["acquired_at_ms"], r["distance_cm"], r["sensor_status"])
            for r in db.execute(
                "SELECT sample_id, acquired_at_ms, distance_cm, sensor_status FROM measurements "
                "WHERE session_id = ? ORDER BY id", (sess["id"],))
        ]
        # batch-score the history for speed, then score live readings one at a time
        proc = SessionProcessor(settings, calibration, cached_scorer(settings, calibration, model, readings))
        for r in readings:
            proc.process(r)
        proc.scorer = IsolationForestScorer(model) if model is not None else None
        return proc

    def forget(self, session_id: str) -> None:
        with self._lock:
            self._processors.pop(session_id, None)

    # --- sessions ---------------------------------------------------------------
    def start_session(self, db, device_id: str, now_ms: int, note: str | None = None) -> dict:
        config_version, calibration_version = self.store.active()
        with self._lock:
            for old in db.execute("SELECT * FROM sessions WHERE device_id = ? AND closed_at_ms IS NULL",
                                  (device_id,)).fetchall():
                self.close_session(db, old, now_ms)
            sid = new_session_id(now_ms)
            with transaction(db):
                db.execute(
                    "INSERT INTO sessions (id, device_id, started_at_ms, config_version, calibration_version, note) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (sid, device_id, now_ms, config_version, calibration_version, note))
            row = db.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
        self.broker.publish("session", {"kind": "started", "session": dict(row)})
        return dict(row)

    def close_session(self, db, sess, now_ms: int) -> None:
        with self._lock:
            proc = self.processor(db, sess)
            events = proc.close()
            with transaction(db):
                alerts = self._store_events(db, sess, events, now_ms)
                db.execute("UPDATE sessions SET closed_at_ms = ? WHERE id = ?", (now_ms, sess["id"]))
            self.forget(sess["id"])
        for kind, alert in alerts:
            self.broker.publish("alert", {"kind": kind, "alert": alert})
        self.broker.publish("session", {"kind": "closed", "session_id": sess["id"], "closed_at_ms": now_ms})

    # --- readings ---------------------------------------------------------------
    def ingest(self, db, device_id: str, payload, now_ms: int) -> tuple[int, dict]:
        t0 = time.perf_counter()
        try:
            sid, reading = parse_reading(payload)
            aux = parse_aux(payload)
        except BadInput as exc:
            return 400, {"status": "bad_input", "error": str(exc)}

        with self._lock:
            sess = db.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
            if sess is None or sess["device_id"] != device_id:
                return 404, {"status": "unknown_session", "error": "no such session for this device"}
            if sess["closed_at_ms"] is not None:
                return 409, {"status": "closed_session", "error": "session is closed; start a new one"}
            if db.execute("SELECT 1 FROM measurements WHERE session_id = ? AND sample_id = ?",
                          (sid, reading.sample_id)).fetchone():
                return 200, {"status": "duplicate", "sample_id": reading.sample_id}

            proc = self.processor(db, sess)
            result = proc.process(reading)
            try:
                with transaction(db):
                    cur = db.execute(
                        "INSERT INTO measurements (session_id, sample_id, acquired_at_ms, distance_cm, "
                        "sensor_status, received_at_ms, volume_l, quality, water_raw, temperature_c, "
                        "humidity_pct) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (sid, reading.sample_id, reading.acquired_at_ms, reading.distance_cm,
                         reading.sensor_status, now_ms, result.volume_l, result.quality,
                         aux["water_raw"], aux["temperature_c"], aux["humidity_pct"]))
                    mid = cur.lastrowid
                    db.executemany(
                        "INSERT INTO detector_outputs (measurement_id, method, score, raw_flag, final_flag, "
                        "config_version) VALUES (?, ?, ?, ?, ?, ?)",
                        [(mid, m, result.outputs[m].score, int(result.outputs[m].raw_flag),
                          int(result.outputs[m].final_flag), sess["config_version"]) for m in METHODS])
                    alerts = self._store_events(db, sess, result.events, now_ms)
                    db.execute("UPDATE devices SET last_seen_ms = ? WHERE id = ?", (now_ms, device_id))
            except Exception:
                self.forget(sid)  # processor state ran ahead of the database; rebuild next time
                raise

        server_ms = (time.perf_counter() - t0) * 1000.0
        settings = proc.settings
        self.broker.publish("reading", {
            "session_id": sid,
            "sample_id": reading.sample_id,
            "acquired_at_ms": reading.acquired_at_ms,
            "received_at_ms": now_ms,
            "distance_cm": reading.distance_cm,
            "sensor_status": reading.sensor_status,
            "quality": result.quality,
            "volume_l": result.volume_l,
            **aux,
            "state": result.state,
            "window_fill": len(proc.window),
            "window_samples": settings.window_samples,
            "gap_reset": result.gap_reset,
            "features": result.features,
            "detectors": detector_snapshot(settings, result.outputs),
            "server_ms": round(server_ms, 2),
        })
        for kind, alert in alerts:
            self.broker.publish("alert", {"kind": kind, "alert": alert})
        return 201, {"status": "created", "sample_id": reading.sample_id, "quality": result.quality,
                     "volume_l": result.volume_l, "server_ms": round(server_ms, 2)}

    def _store_events(self, db, sess, events, now_ms: int) -> list[tuple[str, dict]]:
        out = []
        for ev in events:
            ep = ev.episode
            if ev.kind == "opened":
                db.execute(
                    "INSERT INTO alerts (session_id, method, onset_sample, onset_at_ms, start_volume_l, "
                    "last_volume_l, peak_score, peak_rate_lpm, threshold, status, raised_at_ms, config_version) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
                    (sess["id"], ep.method, ep.onset_sample, ep.onset_at_ms, ep.start_volume_l,
                     ep.last_volume_l, ep.peak_score, ep.peak_rate_lpm, ep.threshold, now_ms,
                     sess["config_version"]))
            else:
                db.execute(
                    "UPDATE alerts SET last_volume_l = ?, peak_score = ?, peak_rate_lpm = ?, status = ?, "
                    "closed_sample = ?, closed_at_ms = ? WHERE session_id = ? AND method = ? AND onset_sample = ?",
                    (ep.last_volume_l, ep.peak_score, ep.peak_rate_lpm, ep.status, ep.closed_sample,
                     ep.closed_at_ms, sess["id"], ep.method, ep.onset_sample))
            row = db.execute("SELECT * FROM alerts WHERE session_id = ? AND method = ? AND onset_sample = ?",
                             (sess["id"], ep.method, ep.onset_sample)).fetchone()
            out.append((ev.kind, dict(row)))
        return out


def detector_snapshot(settings, outputs) -> dict:
    thresholds = {"iforest": settings.iforest_score_threshold, "threshold": settings.threshold_rate_lpm}
    return {
        m: {
            "score": outputs[m].score,
            "threshold": thresholds[m],
            "raw_flag": outputs[m].raw_flag,
            "gate_open": outputs[m].gate_open,
            "final_flag": outputs[m].final_flag,
            "run": outputs[m].run,
            "persistence": settings.persistence_for(m),
        }
        for m in METHODS
    }
