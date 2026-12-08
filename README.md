# FuelSense · Shamwari

IoT fuel-level monitoring and anomaly detection, prototyped on a water tank. On the
bench, an **Arduino Uno** reads three sensors once a second:

- an HC-SR04 ultrasonic sensor over a 1 L tank;
- a resistive water-level sensor;
- a DHT11 temperature and humidity sensor.

It streams the readings over USB to the laptop, where a serial bridge forwards them to
**Shamwari**, a Flask + SQLite app. Shamwari turns each distance into a water level and
volume, runs an Isolation Forest and a fixed-threshold baseline side by side, and pushes
everything live to a browser dashboard. `FuelSense.md` is the full system blueprint, and
`firmware/README.md` covers wiring, the serial protocol and flashing.

## What the dashboard shows

- **Overview:** live volume, the tank drawn to scale, sensor tiles, both detectors and
  each reading's path through the processing chain. On top of that:
  - **Outlook:** time to empty (or to full) at the current net depletion rate, with a
    90 % range. It's fitted to the valid readings of the current phase over the last
    5 minutes, and drawn as a dashed projection past "Now" on the volume chart.
  - **Node checks** with plain-language advice: link delay, cadence, missed echoes, aim
    (for example, echoes coming from past the tank floor), whether the ultrasonic depth
    and the A0 probe agree, and when detection resumes after a warm-up.
  - **Replay:** hover the volume chart and the tank shows that moment's level, or the
    projected level beyond "Now".
- **Session pages:** each session split into draining, steady and rising phases, shown
  as a Trend lane on the chart. Level rises (refills) are measured even when a fast
  refill tripped the spike filter, and the page reports cadence and delivery stats.
- **Insights:** every session of one tank as small multiples on a shared scale, with
  totals, how often the two detectors agree, alert onset-to-screen latency against the
  30 s target, and data quality per session.

All of this is read-only analytics (`app/insights.py`). Detection never uses it, and it
never reads reference labels.

## Email alerts

When an alert opens, Shamwari can email the recipients set on the **Admin** page:

- **At most one email every 20 s.** Alerts that open together, such as the two methods
  flagging the same event seconds apart, share one email. Anything raised while the slot
  is taken goes in the next one.
- **Nothing is lost or doubled.** Each alert is queued in the database and emailed
  exactly once.
  - Failed sends are logged and retried with backoff.
  - A send cut off by a restart is retried with the same Message-ID, so mail systems can
    drop the copy.
  - Switching email on never sends old alerts.
- **Settings:** the SMTP server, sign-in and sender live in `instance\mail.json`, which
  is git-ignored and readable only by your account. `SHAMWARI_MAIL_PASSWORD` overrides
  the password in the file.
  - The password is never shown or logged.
  - It is only sent over TLS, with the server's certificate verified.
  - The log is `instance\logs\mail.log`.
- **Commands:** `flask --app app mail-check` signs in without sending anything;
  `flask --app app mail-test` sends a test email.

Email is optional and runs beside the system: with no internet, alerts still appear on
the dashboard, and the emails go out once the connection is back.

## One-click start (Windows)

Double-click **`start.bat`**. You need Python 3.11, 3.12 or 3.13 installed; get 3.13 from
python.org.

- **First run:** it creates `.venv` and installs the pinned packages, which needs internet
  (about 100 MB). It then checks the frozen configuration, creates the database, an admin
  account and the Uno's device credentials, and starts the system:
  - the server;
  - the serial bridge to the Uno (or an emulated Uno);
  - your browser.

  The admin password is printed once and saved in `instance\admin_credentials.txt`.

- Username: admin
- Password: bv01Zw1nSVIZgr27

- **Later runs:** it confirms setup is intact (repairing anything missing) and starts at
  once.
- **Sensor node:** it prints every serial port and asks which one the live system should
  use. Arduino-compatible ports (the Uno is COM14 on this PC) are marked, and so is the
  port used last time. Type a number, a port name such as `COM14`, `E` for an emulated
  Uno, `N` for none, or `R` to rescan after plugging the board in. Enter, or 15 s without
  a key, takes the default: last time's port if it's still plugged in, otherwise the
  detected Uno. Your choice is remembered in `instance/node_port.json`. The launcher then
  checks that the board runs the Shamwari firmware and starts the serial bridge. Run
  `start.bat --flash` once to upload `firmware/shamwari_uno` to the board.

Press **Q** in the window to stop everything.

| Option | Use it when |
|---|---|
| `--flash` | you want to upload the Uno firmware before starting |
| `--serial COM14` | you want to skip the port list and use this port |
| `--no-prompt` | you want to skip the port list and take the default |
| `--prompt-timeout 30` | you want longer than 15 s to choose |
| `--no-uno` | you want to ignore any Uno on USB |
| `--no-sim` | you want no emulated Uno when no board is found (ESP32 nodes only) |
| `--port 5050` | port 5000 is taken (the ESP32's `SERVER_URL` must match) |
| `--local-only` | you want no network access; ESP32 nodes cannot connect |
| `--no-browser` | you don't want the dashboard opened |
| `--setup-only` | you only want to set up or verify, not start |
| `--repair` | packages or setup seem broken: reinstall and re-check everything |
| `--reset-admin` | you forgot the admin password |

From a terminal, run `start.bat --help` (in PowerShell: `.\start.bat --help`). Logs are
written to `instance\logs\`.

## Manual start (any OS)

```bash
pip install -r requirements.txt
flask --app app demo-setup --password choose-one   # admin user + node-01 device
flask --app app seed-history                       # optional: 4 past sessions
python run.py                                      # http://localhost:5000
python tools/simulate_node.py                      # in a second terminal: a live node
```

Sign in as `admin` and watch the overview. The simulator plays a scenario with normal
discharge and bursts of excessive discharge.

## With the ESP32

1. `flask --app app add-device node-01` prints a key, shown once.
2. Copy `firmware/shamwari_node/secrets.example.h` to `secrets.h` and fill in the Wi-Fi
   details, the laptop's address, and the device ID and key.
3. Flash `firmware/shamwari_node/shamwari_node.ino` with the Arduino ESP32 core. Wire the
   echo pin through a resistor divider; water only.

## Evaluation

```bash
python -m evaluation bootstrap                     # synthetic dataset -> CFG-DEMO-1 (already built)
python -m evaluation run --version CFG-LAB-1 --activate   # recorded sessions + data/reference logs
python -m evaluation equivalence                   # stored live alerts == offline replay
```

Reports are written to `reports/<version>/report.md`.

## Tests

```bash
python -m pytest
```
