"""The automated functional checks of blueprint §8, one test (or more) per check."""

import csv
import io
import json

import pytest

from app.db import connect
from evaluation.__main__ import main as evaluation_main
from fuelsense.processor import Reading
from fuelsense.replay import IsolationForestScorer, collect_episodes, replay
from testbench.tank import simulate

from .conftest import DEVICE, DEVICE_KEY, START_MS, login


def rows(app, sql, *args):
    con = connect(app.config["DATABASE"])
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


# --- valid record stored ----------------------------------------------------------
def test_valid_record_stored(app, node):
    node.start()
    res = node.send(1, START_MS, 30.0)
    assert res.status_code == 201 and res.json["quality"] == "valid"
    m = rows(app, "SELECT * FROM measurements")
    assert len(m) == 1 and m[0]["distance_cm"] == 30.0 and m[0]["volume_l"] > 0
    outs = rows(app, "SELECT method FROM detector_outputs WHERE measurement_id = ?", m[0]["id"])
    assert sorted(o["method"] for o in outs) == ["iforest", "threshold"]


# --- duplicate acknowledged -------------------------------------------------------
def test_duplicate_acknowledged_not_stored_twice(app, node):
    node.start()
    assert node.send(7, START_MS, 30.0).status_code == 201
    again = node.send(7, START_MS, 30.0)
    assert again.status_code == 200 and again.json["status"] == "duplicate"
    assert len(rows(app, "SELECT * FROM measurements")) == 1


# --- malformed input rejected -----------------------------------------------------
@pytest.mark.parametrize("patch", [
    {"sample_id": "seven"},
    {"sample_id": -1},
    {"acquired_at_ms": 12},
    {"distance_cm": "far"},
    {"distance_cm": 0},
    {"distance_cm": None},  # status ok but no distance
    {"sensor_status": "great"},
    {"sensor_status": "timeout"},  # a timeout must not carry a distance
])
def test_malformed_input_rejected(app, node, patch):
    node.start()
    body = {"session_id": node.session_id, "sample_id": 1, "acquired_at_ms": START_MS,
            "distance_cm": 30.0, "sensor_status": "ok", **patch}
    res = node.client.post("/api/v1/readings", json=body, headers=DEVICE)
    assert res.status_code == 400 and res.json["status"] == "bad_input"
    assert rows(app, "SELECT * FROM measurements") == []


def test_missing_fields_and_non_json_rejected(node):
    node.start()
    assert node.client.post("/api/v1/readings", json={"session_id": node.session_id}, headers=DEVICE).status_code == 400
    assert node.client.post("/api/v1/readings", data="not json", headers=DEVICE).status_code == 400


# --- device authentication enforced -----------------------------------------------
def test_device_authentication_enforced(client, node):
    node.start()
    body = {"session_id": node.session_id, "sample_id": 1, "acquired_at_ms": START_MS,
            "distance_cm": 30.0, "sensor_status": "ok"}
    assert client.post("/api/v1/readings", json=body).status_code == 401
    assert client.post("/api/v1/readings", json=body,
                       headers={"X-Device-Id": "node-t", "X-Device-Key": "wrong"}).status_code == 401
    assert client.post("/api/v1/readings", json=body,
                       headers={"X-Device-Id": "node-off", "X-Device-Key": DEVICE_KEY}).status_code == 401
    assert client.post("/api/v1/sessions", json={}).status_code == 401


# --- sensor failure stored as empty rather than zero ------------------------------
def test_sensor_failure_stored_as_empty_not_zero(app, node):
    node.start()
    res = node.send(1, START_MS, None, status="timeout")
    assert res.status_code == 201 and res.json["quality"] == "sensor_error"
    m = rows(app, "SELECT * FROM measurements")[0]
    assert m["distance_cm"] is None and m["volume_l"] is None and m["sensor_status"] == "timeout"


# --- out-of-range and spike readings flagged ---------------------------------------
def test_out_of_range_and_spike_flagged(app, node):
    node.start()
    for i in range(6):
        assert node.send(i + 1, START_MS + i * 1000, 35.0).json["quality"] == "valid"
    assert node.send(7, START_MS + 6000, 47.0).json["quality"] == "spike"
    assert node.send(8, START_MS + 7000, 70.0).json["quality"] == "out_of_range"
    assert node.send(9, START_MS + 8000, 10.5).json["quality"] == "out_of_range"
    flagged = rows(app, "SELECT quality, volume_l FROM measurements WHERE quality != 'valid'")
    assert {r["quality"] for r in flagged} == {"spike", "out_of_range"}
    assert all(r["volume_l"] is None for r in flagged)


# --- gap reset ------------------------------------------------------------------------
def test_gap_resets_history_and_closes_open_alert_as_interrupted(app, node, signed_in):
    node.start()
    sim = simulate("gap", "excessive", START_MS, seed=11)
    # stream up to the middle of the first excessive discharge
    ev = next(e for e in sim.reference_events if e["event_type"] == "excessive_discharge")
    before = [r for r in sim.records if r["acquired_at_ms"] < ev["end_ms"]]
    node.send_records(before)
    open_ids = [r["id"] for r in rows(app, "SELECT id FROM alerts WHERE status = 'open'")]
    assert open_ids, "expected an open alert during the discharge"
    last = before[-1]
    res = node.send(last["sample_id"] + 1, last["acquired_at_ms"] + 20_000, last["distance_cm"])
    assert res.status_code == 201
    after = {r["id"]: r["status"] for r in rows(app, "SELECT id, status FROM alerts")}
    assert all(after[i] == "interrupted" for i in open_ids)
    assert "open" not in after.values()
    status = signed_in.get("/api/status").json
    assert status["processing_state"] == "warming_up"


# --- sign-in required / wrong password refused ----------------------------------------
def test_sign_in_required(client):
    for path in ("/", "/alerts", "/sessions", "/admin"):
        res = client.get(path)
        assert res.status_code == 302 and "/login" in res.headers["Location"]
    for path in ("/api/status", "/api/series", "/api/alerts", "/api/stream"):
        assert client.get(path).status_code == 401


def test_wrong_password_refused(client):
    res = login(client, password="not it")
    assert res.status_code == 401
    assert client.get("/").status_code == 302
    assert login(client).status_code == 302
    assert client.get("/").status_code == 200


def test_admin_pages_need_admin_role(client):
    login(client, "viewer", "viewer pass")
    assert client.get("/").status_code == 200
    assert client.get("/admin").status_code == 403


def test_state_changing_requests_need_csrf_token(signed_in):
    assert signed_in.post("/admin/users", data={"username": "x", "password": "longenough", "role": "viewer"}).status_code == 400


# --- stale indicator shown -------------------------------------------------------------
def test_stale_indicator(node, signed_in, clock):
    node.start()
    node.send(1, START_MS, 30.0)
    assert signed_in.get("/api/status").json["connection"] == "live"
    clock.now += 3500  # more than three 1 s sampling intervals
    st = signed_in.get("/api/status").json
    assert st["connection"] == "stale" and st["state"] == "stale"
    assert st["latest_valid"]["volume_l"] is not None  # volume is still shown, labelled as old


# --- alerts raised for both methods, and live == offline --------------------------------
@pytest.fixture
def excessive_session(app, node):
    node.start()
    sim = simulate("both", "excessive", START_MS, seed=5)
    node.send_records(sim.records)
    return sim


def test_alerts_raised_for_both_methods(app, excessive_session):
    methods = {r["method"] for r in rows(app, "SELECT method FROM alerts")}
    assert methods == {"iforest", "threshold"}


def test_live_alerts_identical_to_offline_evaluation(app, node, excessive_session, capsys):
    stored = rows(app, "SELECT method, onset_sample, status, closed_sample FROM alerts ORDER BY onset_at_ms, method")
    sess = rows(app, "SELECT * FROM sessions")[0]
    readings = [Reading(m["sample_id"], m["acquired_at_ms"], m["distance_cm"], m["sensor_status"])
                for m in rows(app, "SELECT * FROM measurements ORDER BY id")]
    store = app.extensions["fuelsense"].store
    settings = store.settings(sess["config_version"])
    _, results, _ = replay(settings, store.calibration(sess["calibration_version"]),
                           IsolationForestScorer(store.model(sess["config_version"])), readings)
    offline = [{k: e[k] for k in ("method", "onset_sample", "status", "closed_sample")}
               for e in collect_episodes(results)]
    assert stored and offline == stored
    # and the evaluation's own command agrees
    assert evaluation_main(["equivalence", "--db", app.config["DATABASE"]]) == 0
    assert "identical" in capsys.readouterr().out


def test_server_restart_rebuilds_identical_state(app, node, clock):
    node.start()
    sim = simulate("restart", "excessive", START_MS, seed=5)
    half = len(sim.records) // 2
    node.send_records(sim.records[:half])
    app.extensions["fuelsense"].pipeline._processors.clear()  # as after a restart
    node.send_records(sim.records[half:])
    sess = rows(app, "SELECT * FROM sessions")[0]
    assert evaluation_main(["equivalence", "--db", app.config["DATABASE"], "--session", sess["id"]]) == 0


# --- label fields ignored by processing -------------------------------------------------
def test_label_fields_ignored_by_processing(app, client, clock):
    from .conftest import Node

    sim = simulate("labels", "excessive", START_MS, seed=5)
    a, b = Node(client, clock), Node(client, clock)
    a.start()
    for r in sim.records:
        a.send(r["sample_id"], r["acquired_at_ms"], r["distance_cm"], r["sensor_status"])
    b.start()
    for r in sim.records:
        b.send(r["sample_id"], r["acquired_at_ms"], r["distance_cm"], r["sensor_status"],
               label="excessive", reference_event="theft")
    key = lambda sid: [(r["method"], r["onset_sample"], r["status"]) for r in rows(
        app, "SELECT * FROM alerts WHERE session_id = ? ORDER BY onset_at_ms, method", sid)]
    assert key(a.session_id) == key(b.session_id) and key(a.session_id)
    # labelling an alert afterwards changes nothing on replay either
    con = connect(app.config["DATABASE"])
    con.execute("UPDATE alerts SET label = 'false_alert'")
    con.close()
    assert evaluation_main(["equivalence", "--db", app.config["DATABASE"]]) == 0
    assert "label" not in Reading.__dataclass_fields__


# --- CSV export complete ------------------------------------------------------------------
def test_csv_export_complete(app, node, signed_in):
    node.start()
    node.send(1, START_MS, 30.0)
    node.send(2, START_MS + 1000, None, status="timeout")
    node.send(3, START_MS + 2000, 30.1)
    res = signed_in.get(f"/sessions/{node.session_id}/export.csv")
    assert res.status_code == 200 and res.mimetype == "text/csv"
    lines = res.get_data(as_text=True).splitlines()
    first = lines[0]
    for needle in (f"session={node.session_id}", "config=", "calibration=", "threshold_rate_lpm=",
                   "iforest_score_threshold="):
        assert needle in first
    table = list(csv.reader(io.StringIO("\n".join(lines[1:]))))
    header, body = table[0], table[1:]
    assert all("[" in h and h.endswith("]") for h in header)  # units in every column name
    assert len(body) == 3
    timeout = body[1]
    assert timeout[header.index("distance [cm]")] == "" and timeout[header.index("volume [L]")] == ""


# --- closed sessions refused ---------------------------------------------------------------
def test_closed_sessions_refused(node):
    node.start()
    assert node.send(1, START_MS, 30.0).status_code == 201
    assert node.client.post(f"/api/v1/sessions/{node.session_id}/close", headers=DEVICE).status_code == 200
    res = node.send(2, START_MS + 1000, 30.0)
    assert res.status_code == 409 and res.json["status"] == "closed_session"


def test_unknown_session_refused(node):
    node.start()
    node.session_id = "S-nope"
    assert node.send(1, START_MS, 30.0).status_code == 404


def test_new_session_closes_the_previous_one(app, node):
    node.start()
    first = node.session_id
    node.start()
    closed = rows(app, "SELECT closed_at_ms FROM sessions WHERE id = ?", first)[0]
    assert closed["closed_at_ms"] is not None


# --- display acknowledgement (F25) ------------------------------------------------------------
def test_display_acknowledgement_recorded_once(app, signed_in, excessive_session):
    alert = rows(app, "SELECT id FROM alerts LIMIT 1")[0]
    with signed_in.session_transaction() as s:
        csrf = s["csrf"]
    url = f"/api/alerts/{alert['id']}/displayed"
    first = signed_in.post(url, json={"displayed_at_ms": START_MS + 99}, headers={"X-CSRF-Token": csrf})
    again = signed_in.post(url, json={"displayed_at_ms": START_MS + 500}, headers={"X-CSRF-Token": csrf})
    assert first.json["recorded"] and not again.json["recorded"]
    assert again.json["displayed_at_ms"] == START_MS + 99


# --- the pages render ----------------------------------------------------------------------------
def test_pages_render(app, signed_in, excessive_session):
    alert = rows(app, "SELECT id FROM alerts LIMIT 1")[0]
    sess = rows(app, "SELECT id FROM sessions")[0]
    for path in ("/", "/alerts", f"/alerts/{alert['id']}", "/sessions", f"/sessions/{sess['id']}", "/admin",
                 f"/?session={sess['id']}", "/alerts?method=iforest&status=closed"):
        assert signed_in.get(path).status_code == 200, path
    assert "Unusual depletion – investigate" in signed_in.get(f"/alerts/{alert['id']}").get_data(as_text=True)
    status = signed_in.get("/api/status").json
    assert json.dumps(status)  # serialisable
    series = signed_in.get("/api/series").json
    assert len(series["points"]["id"]) == len(excessive_session.records)
