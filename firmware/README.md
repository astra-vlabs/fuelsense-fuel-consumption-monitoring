# Firmware

| Sketch | Board | Link | Status |
|---|---|---|---|
| `shamwari_uno/` | Arduino Uno | USB serial to the laptop (`python -m nodebridge`) | **In use on the bench** |
| `lesley_test.ino` | Arduino Uno | Serial Monitor only | Verified hardware test (baseline; `logs.txt`) |
| `shamwari_node/` | ESP32 | Wi-Fi, HTTP to the API | For a future networked node |

## Uno node (`shamwari_uno`)

It uses the same wiring and tank arithmetic as the verified test, so the Serial Monitor
shows the readings in `logs.txt`. The water sensor is now named as what it is, a
water-level sensor, not a soil sensor.

| Part | Pin |
|---|---|
| HC-SR04 ultrasonic | TRIG **D3**, ECHO **D4**, 5V, GND |
| DHT11 temperature / humidity | data **D2** (pull-up), 5V, GND |
| Resistive water-level sensor | signal **A0**, 5V, GND |

**The final tank** reads **9.0 cm** from the sensor face to the floor when empty and
holds 1.0 L when full (`TANK_HEIGHT_CM = 9.0`, `TANK_CAPACITY_LITRES = 1.0`). Water
depth is `9 - distance`, the level is `depth / 9` and the volume is `level * 1.0 L`.
For example, 4.5 cm gives a depth of 4.50 cm, 50.00 % and 0.50 L. The server reaches the same figures
from the raw distance through calibration `CAL-UNO-2` (configuration `CFG-UNO-4`).
Because the HC-SR04 can't measure closer than 2 cm, the calibrated range stops at
2.25 cm, which is 0.75 L.

The first bench tests used a 15 cm tank: depth `15 - distance`, so 9.14 cm gave 5.86 cm,
39.06 % and 0.39 L (`logs.txt`). Calibration `CAL-UNO-1` still reproduces those figures,
and `tests/test_uno.py` checks them; sessions recorded then keep `CAL-UNO-1`.

**Changes from the test sketch** (blueprint section 4.1):

- One reading per second on a `millis()` schedule (F1). The DHT11 library caches its
  value for 2 s.
- Three pings per reading, with the median of the valid ones (F2). Fewer than two
  valid pings, or an echo outside the HC-SR04's 2-400 cm range, makes the reading
  invalid.
- An invalid reading is sent with `distance_cm: null` and `status: "timeout"`, never as
  zero (F3). It is **skipped silently**: no error text on the Serial Monitor, no tank
  figures, nothing on the dashboard, and the last valid volume stays on screen. The
  server still stores it as `sensor_error`, for traceability and the CSV export, and it
  never reaches the volume or the detectors.
- Every reading carries a sequence number and `millis()` (F4). The bridge adds the
  session and the wall-clock time.
- 115200 baud (was 9600), and a 4 s watchdog so a hung sensor read resets the board.

**Serial protocol**, one message per line:

```
@FS {"type":"boot","fw":"shamwari-uno 1.0.0","interval_ms":1000,"tank_height_cm":15.00,...}*hh
@FS {"type":"reading","seq":7,"ms":7019,"distance_cm":9.141,"status":"ok","pings":3,"water_raw":462,"temperature_c":28.5,"humidity_pct":28.0}*hh
```

`hh` is the XOR of the JSON's bytes, as two hex digits. Any other line is
human-readable text and the bridge ignores it.

### Flashing

```bat
start.bat --flash                     :: compile, upload, then start everything
.venv\Scripts\python -m nodebridge.flash --port COM14
```

Both use the `arduino-cli` bundled with the Arduino IDE 2, and install the AVR core
and the *DHT sensor library* / *Adafruit Unified Sensor* libraries if they are missing.
Close the IDE's Serial Monitor first: it holds the port.

### Over-water check

With the HC-SR04 over the tank, water 2.25-9 cm below it, and start.bat stopped:

```bat
.venv\Scripts\python -m nodebridge.verify --port COM14
```

For each valid reading, it compares the depth, level and volume the Uno prints with the
server's calibration of the same raw distance, and ends with PASS or FAIL. It exits 2
when it sees no in-tank reading, which means the sensor is not over the water.

Readings closer than 2.25 cm, the calibrated top just past the HC-SR04's blind zone, are
listed as "not compared". The firmware still computes a level there, but the server
doesn't report a volume beyond the calibrated range. Within the config's 0.3 cm
`range_tolerance_cm` it holds the reading at 0.85 L; further out it flags the reading as
out of range.

### Bench diagnostic build

`python -m nodebridge.flash --port COM14 --diag` uploads a build compiled with
`-DSHAMWARI_DIAG`. It lets you exercise the whole system on the real board when the
sensor is not over water:

- **Forced no-echo samples:** a fixed pattern of samples gets a 200 us echo timeout, so
  the real `pulseIn()` times out and the sample goes out as "no valid reading". That is
  2 in every 10, plus a run of 4 once a minute, which is longer than the gap limit.
- **Scaled distances:** valid echoes are multiplied by 0.05, so a wall about 175 cm away
  reads as roughly 8.8 cm, inside the tank.
- **Marked sessions:** the boot message says `shamwari-uno 1.0.0-diag`, so these sessions
  are never mistaken for tank data.

The normal build is byte-for-byte unchanged. Re-flash it with
`python -m nodebridge.flash --port COM14`.

### Notes from bench testing (26 Oct 2026)

- On this PC the Uno enumerates as **COM14**, through an FTDI FT232R (VID 0403). The
  task notes said COM6. `start.bat` finds either automatically; force one with
  `--serial COMx`.
- Opening the port resets the Uno. For about 1.5 s, until the boot message, the
  Windows FTDI driver replays stale buffered text (100-200 KB). The bridge ignores
  everything until the boot message and drops replayed readings, so a replay can never
  split a session or duplicate a sample.
- With the diagnostic build, the board's real `pulseIn()` timeouts went all the way to the
  database as `sensor_error`, matching the drop pattern exactly. The dashboard held 0.41 L
  and the last valid distance, with no error wording.
- **Gap-rule jitter:** the bench showed that two lost samples give a gap of 2966-3015 ms,
  right on the 3 s limit, because of clock-sync re-anchoring. Configs from CFG-UNO-3 on
  allow half an interval of slack (`sampling.gap_tolerance_intervals: 0.5`). Two missed
  readings no longer reset the history; three still do.
- Unplanned events, both handled without intervention:
  - **USB dropout:** the connection dropped ("Access is denied" from Windows). The
    bridge closed the session, reconnected to COM14 by itself, and the restarted board
    began a new session.
  - **Genuine no-echo:** while something was held 4-30 cm in front of the sensor, it
    gave a real "no valid reading" (outside the diagnostic pattern). It was stored as
    `sensor_error` with no distance or volume, and the dashboard skipped it silently.
- A good echo of about 175 cm means the HC-SR04 is not over the tank. It is stored as
  `out_of_range`, with no volume, and the dashboard says so.
- **Over water (demo session S-20261026-205216-5651):** each of the 22 in-range
  readings was stored with exactly the firmware's volume (for example 10.80 cm,
  0.28 L, and 8.15 cm, 0.46 L). The no-echo samples were skipped silently.
