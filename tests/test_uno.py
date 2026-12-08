"""The Arduino Uno node: verified tank maths, serial protocol, clock sync and the bridge
to the API and database (blueprint F1-F12 through the USB path)."""

import pytest

from app.db import connect
from fuelsense.settings import ConfigStore
from nodebridge.bridge import Bridge, FatalBridgeError
from nodebridge.protocol import Boot, ProtocolError, Reading, checksum, encode, parse_line
from nodebridge.timesync import ClockSync

from .conftest import DEVICE_KEY, ROOT, START_MS

UNO = {"X-Device-Id": "uno-01", "X-Device-Key": DEVICE_KEY}


# --------------------------------------------------------------- verified tank maths
@pytest.mark.parametrize("sent_cm, depth_cm, level_pct, volume_l", [
    # firmware/logs.txt: the firmware's own unrounded distances, sent to 0.001 cm
    (9.141, 5.86, 39.06, 0.39),
    (7.494, 7.51, 50.04, 0.50),
])
def test_calibration_reproduces_the_verified_readings(sent_cm, depth_cm, level_pct, volume_l):
    cal = ConfigStore(ROOT / "config").calibration("CAL-UNO-1")
    assert cal.capacity_l == 1.0 and cal.tank["floor_distance_cm"] == 15.0
    v = cal.volume(sent_cm)
    assert round(15.0 - sent_cm, 2) == depth_cm
    assert round(100 * v / cal.capacity_l, 2) == level_pct
    assert round(v, 2) == volume_l


def test_readings_outside_the_tank_are_not_converted():
    cal = ConfigStore(ROOT / "config").calibration("CAL-UNO-1")
    assert cal.volume(15.8) is None  # "water level below the tank range" in the firmware
    assert cal.volume(1.0) is None  # inside the HC-SR04's blind zone


# --------------------------------------------------------------- serial protocol
def firmware_line(payload: str) -> str:
    """Exactly what shamwari_uno.ino prints: @FS, the JSON, '*', two upper-case hex digits."""
    return f"@FS {payload}*{checksum(payload):02X}"


def test_parses_the_firmware_reading_line():
    line = firmware_line('{"type":"reading","seq":7,"ms":7012,"distance_cm":9.141,"status":"ok","pings":3,'
                         '"water_raw":462,"temperature_c":28.5,"humidity_pct":28.0}')
    r = parse_line(line + "\r\n")
    assert isinstance(r, Reading) and r.valid
    assert (r.seq, r.uno_ms, r.distance_cm, r.water_raw, r.temperature_c, r.humidity_pct) == \
        (7, 7012, 9.141, 462, 28.5, 28.0)


def test_no_echo_reading_carries_no_distance():
    r = parse_line(firmware_line('{"type":"reading","seq":8,"ms":8012,"distance_cm":null,"status":"timeout",'
                                 '"pings":0,"water_raw":462,"temperature_c":null,"humidity_pct":null}'))
    assert not r.valid and r.distance_cm is None and r.temperature_c is None


def test_boot_line_and_human_text():
    boot = parse_line(firmware_line('{"type":"boot","fw":"shamwari-uno 1.0.0","interval_ms":1000,'
                                    '"tank_height_cm":15.00,"tank_capacity_l":1.000,"pins":"trig=D3"}'))
    assert isinstance(boot, Boot) and boot.interval_ms == 1000 and boot.tank_height_cm == 15.0
    for text in ("Water Sensor Raw: 462", "Estimated Volume: 0.39 litres", "", "=========="):
        assert parse_line(text) is None


@pytest.mark.parametrize("bad", [
    '@FS {"type":"reading","seq":1,"ms":1,"distance_cm":9.1,"status":"ok"}*00',  # wrong checksum
    firmware_line('{"type":"reading","seq":1,"ms":1,"distance_cm":9.1,"status":"great"}'),
    firmware_line('{"type":"reading","seq":1,"ms":1,"distance_cm":null,"status":"ok"}'),
    firmware_line('{"type":"reading","seq":1,"ms":1,"distance_cm":9.1,"status":"ok","water_raw":5000}'),
    firmware_line('{"type":"reading","seq":0,"ms":1,"distance_cm":9.1,"status":"ok"}'),
    firmware_line('{"type":"mystery"}'),
    "@FS {not json*1A",
])
def test_corrupt_machine_lines_are_rejected(bad):
    with pytest.raises(ProtocolError):
        parse_line(bad)


def test_encode_round_trip():
    msg = {"type": "reading", "seq": 3, "ms": 3000, "distance_cm": 12.5, "status": "ok"}
    assert parse_line(encode(msg)).distance_cm == 12.5


# --------------------------------------------------------------- clock sync
def test_clock_sync_follows_the_board_clock_through_bursts():
    sync = ClockSync()
    base = 1_790_000_000_000
    assert sync.acquired_at(1000, base + 1000 + 30) == base + 1030
    assert sync.acquired_at(2000, base + 2000 + 12) == base + 2012  # a faster line lowers the offset
    # four buffered lines arrive together much later: the 1 s spacing survives
    times = [sync.acquired_at(ms, base + 6500) for ms in (3000, 4000, 5000, 6000)]
    assert [b - a for a, b in zip(times, times[1:])] == [1000, 1000, 1000]
    assert all(t <= base + 6500 for t in times)  # never in the future


def test_clock_sync_resets_when_the_board_restarts():
    sync = ClockSync()
    sync.acquired_at(50_000, 1_000_050_000)
    t = sync.acquired_at(1_000, 1_000_060_000)  # millis() went back to 1 s
    assert t == 1_000_060_000 - 0 and sync.last_uno_ms == 1_000


# --------------------------------------------------------------- bridge -> API -> database
class ClientApi:
    """The bridge's Api, talking to the Flask test client; can simulate an outage."""

    def __init__(self, client, clock):
        self.client, self.clock = client, clock
        self.down = False

    def post(self, path, body):
        if self.down:
            raise ConnectionError("server down")
        self.clock.now += 5
        res = self.client.post(path, json=body, headers=UNO)
        return res.status_code, res.get_json() or {}


def rows(app, sql, *args):
    con = connect(app.config["DATABASE"])
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def reading_line(seq, ms, distance, water=462, temp=28.5, rh=28.0):
    status = "ok" if distance is not None else "timeout"
    return encode({"type": "reading", "seq": seq, "ms": ms, "distance_cm": distance, "status": status,
                   "pings": 3 if distance is not None else 0, "water_raw": water, "temperature_c": temp,
                   "humidity_pct": rh})


@pytest.fixture
def bridge(uno_app, clock):
    api = ClientApi(uno_app.test_client(), clock)
    b = Bridge(api, log=lambda *_: None, clock=lambda: clock.now / 1000)
    b.api_impl = api
    return b


def feed(bridge, clock, lines, step_ms=1000):
    for line in lines:
        clock.now += step_ms
        bridge.handle_line(line, clock.now)
        bridge.flush(now=clock.now / 1000)


def test_bridge_stores_readings_with_the_other_sensors(uno_app, bridge, clock):
    feed(bridge, clock, [
        "==================================",
        encode({"type": "boot", "fw": "shamwari-uno 1.0.0", "interval_ms": 1000}),
        reading_line(1, 1000, 9.141),
        "Water Sensor Raw: 462",
        reading_line(2, 2000, 7.494, water=455, temp=28.6, rh=29.0),
    ])
    m = rows(uno_app, "SELECT * FROM measurements ORDER BY sample_id")
    assert [r["quality"] for r in m] == ["valid", "valid"]
    assert round(m[0]["volume_l"], 2) == 0.39 and round(m[1]["volume_l"], 2) == 0.50
    assert (m[1]["water_raw"], m[1]["temperature_c"], m[1]["humidity_pct"]) == (455, 28.6, 29.0)
    sess = rows(uno_app, "SELECT * FROM sessions")[0]
    assert sess["device_id"] == "uno-01" and sess["config_version"] == "CFG-UNO-1"
    assert "Arduino Uno" in sess["note"]


def test_no_echo_samples_are_kept_out_of_the_volume_and_alerts(uno_app, bridge, clock):
    client = uno_app.test_client()
    from .conftest import login

    login(client)
    feed(bridge, clock, [reading_line(i, i * 1000, 9.141) for i in range(1, 6)])
    feed(bridge, clock, [reading_line(6, 6000, None), reading_line(7, 7000, None)])
    m = rows(uno_app, "SELECT * FROM measurements WHERE sample_id >= 6")
    assert [r["quality"] for r in m] == ["sensor_error", "sensor_error"]
    assert all(r["distance_cm"] is None and r["volume_l"] is None for r in m)  # never zero, no false volume
    st = client.get("/api/status").get_json()
    assert st["latest_valid"]["sample_id"] == 5 and round(st["latest_valid"]["volume_l"], 2) == 0.39
    assert st["open_alerts"] == [] and st["connection"] == "live"
    feed(bridge, clock, [reading_line(8, 8000, 9.150)])  # valid readings resume normally
    assert client.get("/api/status").get_json()["latest_valid"]["sample_id"] == 8


def test_corrupt_lines_are_dropped_and_counted(uno_app, bridge, clock):
    good = reading_line(1, 1000, 9.141)
    feed(bridge, clock, [good[:-2] + "00", good])
    assert bridge.stats["corrupt"] == 1 and len(rows(uno_app, "SELECT * FROM measurements")) == 1


def test_outage_queues_readings_and_retries_with_the_same_sample_ids(uno_app, bridge, clock):
    feed(bridge, clock, [reading_line(1, 1000, 9.141)])
    bridge.api_impl.down = True
    feed(bridge, clock, [reading_line(i, i * 1000, 9.141) for i in range(2, 6)])
    assert len(bridge.queue) == 4 and len(rows(uno_app, "SELECT * FROM measurements")) == 1
    bridge.api_impl.down = False
    clock.now += 30_000
    bridge.flush(now=clock.now / 1000)
    ids = [r["sample_id"] for r in rows(uno_app, "SELECT sample_id FROM measurements ORDER BY id")]
    assert ids == [1, 2, 3, 4, 5] and not bridge.queue
    times = [r["acquired_at_ms"] for r in rows(uno_app, "SELECT acquired_at_ms FROM measurements ORDER BY id")]
    assert [b - a for a, b in zip(times, times[1:])] == [1000] * 4  # timestamps from the board clock


def test_board_reset_starts_a_new_session(uno_app, bridge, clock):
    feed(bridge, clock, [reading_line(1, 1000, 9.141), reading_line(2, 2000, 9.141)])
    feed(bridge, clock, [reading_line(1, 900, 9.2)])  # seq went back without a boot line
    sessions = rows(uno_app, "SELECT * FROM sessions ORDER BY started_at_ms")
    assert len(sessions) == 2 and sessions[0]["closed_at_ms"] is not None


def test_session_closed_by_an_admin_continues_in_a_new_one(uno_app, bridge, clock):
    feed(bridge, clock, [reading_line(1, 1000, 9.141)])
    sid = bridge.sessions[bridge.epoch]
    uno_app.test_client().post(f"/api/v1/sessions/{sid}/close", headers=UNO)
    feed(bridge, clock, [reading_line(2, 2000, 9.141)])
    assert bridge.sessions[bridge.epoch] != sid
    assert rows(uno_app, "SELECT session_id FROM measurements WHERE sample_id = 2")[0]["session_id"] != sid


def test_wrong_key_stops_the_bridge(uno_app, clock):
    class BadKey(ClientApi):
        def post(self, path, body):
            res = self.client.post(path, json=body, headers={"X-Device-Id": "uno-01", "X-Device-Key": "nope"})
            return res.status_code, res.get_json() or {}

    b = Bridge(BadKey(uno_app.test_client(), clock), log=lambda *_: None)
    b.handle_line(reading_line(1, 1000, 9.141), clock.now)
    with pytest.raises(FatalBridgeError):
        b.flush(now=clock.now / 1000)


def test_aux_values_are_validated(uno_app, clock):
    client = uno_app.test_client()
    sid = client.post("/api/v1/sessions", json={}, headers=UNO).get_json()["session_id"]
    base = {"session_id": sid, "sample_id": 1, "acquired_at_ms": START_MS, "distance_cm": 9.1, "sensor_status": "ok"}
    assert client.post("/api/v1/readings", json={**base, "humidity_pct": 140}, headers=UNO).status_code == 400
    assert client.post("/api/v1/readings", json={**base, "water_raw": 1.5}, headers=UNO).status_code == 400
    assert client.post("/api/v1/readings", json={**base, "temperature_c": None}, headers=UNO).status_code == 201


def test_emulated_uno_speaks_the_protocol():
    from nodebridge.emulator import EmulatedUno

    uno = EmulatedUno(seed=1, speed=500, corrupt_p=0.0, timeout=0.5)
    messages = []
    while len([m for m in messages if isinstance(m, Reading)]) < 20:
        line = uno.readline().decode()
        m = parse_line(line)
        if m is not None:
            messages.append(m)
    assert isinstance(messages[0], Boot)
    readings = [m for m in messages if isinstance(m, Reading)]
    assert [r.seq for r in readings] == list(range(1, 21))
    assert all(2.0 <= r.distance_cm <= 15.0 for r in readings if r.valid)
    assert all(r.water_raw is not None and r.temperature_c is not None for r in readings)


def test_firmware_and_protocol_agree_on_field_names():
    """The sketch builds its JSON by hand; keep its keys in step with the parser."""
    sketch = (ROOT / "firmware" / "shamwari_uno" / "shamwari_uno.ino").read_text(encoding="utf-8")
    for key in ("seq", "ms", "distance_cm", "status", "pings", "water_raw", "temperature_c", "humidity_pct",
                "fw", "interval_ms", "tank_height_cm", "tank_capacity_l"):
        assert f'putKey("{key}")' in sketch, key
    # the firmware's own tank maths must match the final tank's calibration (9 cm empty, 1.0 L)
    import re

    cal = ConfigStore(ROOT / "config").calibration("CAL-UNO-2")
    height = float(re.search(r"TANK_HEIGHT_CM = ([\d.]+)", sketch).group(1))
    assert height == cal.tank["floor_distance_cm"] == cal.max_distance_cm == 9.0
    assert "TANK_CAPACITY_LITRES = 1.0" in sketch and cal.capacity_l == 1.0
    assert "Soil" not in sketch and "SOIL" not in sketch


def test_driver_replay_after_opening_the_port_is_ignored(uno_app, bridge, clock):
    """Measured on the bench: the FTDI driver replays stale text for ~1.5 s after the port
    opens, until the reset Uno sends its boot message."""
    bridge.port_opened(clock.now)
    stale = reading_line(812, 812_000, 9.141)
    feed(bridge, clock, ["5.41 cm (water level below the tank range)", stale, stale], step_ms=100)
    assert rows(uno_app, "SELECT * FROM measurements") == [] and bridge.stats["before_boot"] == 2
    feed(bridge, clock, [encode({"type": "boot", "fw": "shamwari-uno 1.0.0", "interval_ms": 1000}),
                         reading_line(1, 20, 9.141)])
    assert [r["sample_id"] for r in rows(uno_app, "SELECT sample_id FROM measurements")] == [1]


def test_stale_replayed_reading_does_not_split_the_session(uno_app, bridge, clock):
    feed(bridge, clock, [reading_line(i, i * 1000, 9.141) for i in range(10, 15)])
    feed(bridge, clock, [reading_line(12, 12_000, 9.141), reading_line(14, 14_000, 9.141)])  # replays
    feed(bridge, clock, [reading_line(15, 15_000, 9.141)])
    assert len(rows(uno_app, "SELECT * FROM sessions")) == 1 and bridge.stats["stale"] == 2
    assert len(rows(uno_app, "SELECT * FROM measurements")) == 6


def test_bridge_without_a_reset_on_open_still_starts(uno_app, bridge, clock):
    bridge.port_opened(clock.now, boot_wait_ms=3000)
    feed(bridge, clock, [reading_line(40 + i, 40_000 + i * 1000, 9.141) for i in range(6)])
    assert len(rows(uno_app, "SELECT * FROM measurements")) == 4  # first 2 s waited for a boot


# --------------------------------------------------------------- over-water check tool
def firmware_block(seq, distance, depth, level, volume):
    """A machine line plus the human block, exactly as shamwari_uno.ino prints them."""
    return [reading_line(seq, seq * 1000, distance), "----------------------------------",
            "Water Sensor Raw: 462", "Temperature: 28.50 C", "Humidity: 28.00 %",
            f"Ultrasonic Distance: {distance:.2f} cm", f"Water Depth: {depth} cm",
            f"Estimated Tank Level: {level} %", f"Estimated Volume: {volume} litres"]


def test_verify_tool_agrees_with_the_verified_log():
    from nodebridge.verify import collect, compare

    cal = ConfigStore(ROOT / "config").calibration("CAL-UNO-1")
    lines = [encode({"type": "boot", "fw": "shamwari-uno 1.0.0", "interval_ms": 1000}),
             *firmware_block(1, 9.141, "5.86", "39.06", "0.39"),   # firmware/logs.txt, first block
             reading_line(2, 2000, None),                           # no echo: silent, skipped
             reading_line(3, 3000, 175.4), "Ultrasonic Distance: 175.40 cm (water level below the tank range)",
             *firmware_block(4, 7.494, "7.51", "50.04", "0.50")]   # firmware/logs.txt, second block
    results = [compare(r, fw, cal) for r, fw in collect(lines, 10)]
    assert [r["distance"] for r in results] == [9.141, 7.494]
    assert all(r["ok"] for r in results)


def test_verify_tool_reports_a_mismatch():
    from nodebridge.verify import collect, compare

    cal = ConfigStore(ROOT / "config").calibration("CAL-UNO-1")
    lines = [encode({"type": "boot", "fw": "x", "interval_ms": 1000}),
             *firmware_block(1, 9.141, "5.86", "39.06", "0.45")]  # a firmware with a different tank size
    (r,) = [compare(rd, fw, cal) for rd, fw in collect(lines, 10)]
    assert r["ok"] is False


def test_verify_tool_skips_readings_above_the_calibrated_top():
    """A full tank: 2.02 cm is in the firmware's arithmetic (86.53 %) but above the
    calibrated top (2.25 cm, past the HC-SR04 blind zone), so it is not compared."""
    from nodebridge.verify import collect, compare

    cal = ConfigStore(ROOT / "config").calibration("CAL-UNO-1")
    lines = [encode({"type": "boot", "fw": "shamwari-uno 1.0.0", "interval_ms": 1000}),
             *firmware_block(1, 2.024, "12.98", "86.51", "0.87")]
    (r,) = [compare(rd, fw, cal) for rd, fw in collect(lines, 10)]
    assert r["ok"] is None and r["server"]["volume"] is None
