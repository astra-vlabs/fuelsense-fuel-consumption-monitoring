"""Session CSV export (F28): a settings line first, units in every column name, and
empty cells (never zeros) where a value is missing."""

from __future__ import annotations

import csv
import io
from datetime import datetime

from . import queries

COLUMNS = [
    ("sample_id [count]", lambda r: r["sample_id"]),
    ("acquired_at [ISO 8601 local]", lambda r: datetime.fromtimestamp(r["acquired_at_ms"] / 1000).isoformat(timespec="milliseconds")),
    ("acquired_at [ms since epoch]", lambda r: r["acquired_at_ms"]),
    ("received_at [ms since epoch]", lambda r: r["received_at_ms"]),
    ("distance [cm]", lambda r: r["distance_cm"]),
    ("sensor_status [text]", lambda r: r["sensor_status"]),
    ("quality [text]", lambda r: r["quality"]),
    ("volume [L]", lambda r: r["volume_l"]),
    ("iforest_score [unitless]", lambda r: r["if_score"]),
    ("iforest_raw_flag [0/1]", lambda r: r["if_raw"]),
    ("iforest_final_flag [0/1]", lambda r: r["if_flag"]),
    ("trailing_depletion_rate [L/min]", lambda r: r["rate"]),
    ("threshold_raw_flag [0/1]", lambda r: r["th_raw"]),
    ("threshold_final_flag [0/1]", lambda r: r["th_flag"]),
    ("water_level_sensor [ADC 0-1023]", lambda r: r["water_raw"]),
    ("air_temperature [degC]", lambda r: r["temperature_c"]),
    ("relative_humidity [%RH]", lambda r: r["humidity_pct"]),
]


def settings_line(sess, settings, exported_at_ms: int) -> str:
    parts = [
        f"session={sess['id']}",
        f"device={sess['device_id']}",
        f"config={sess['config_version']}",
        f"calibration={sess['calibration_version']}",
        f"threshold_rate_lpm={settings.threshold_rate_lpm}",
        f"iforest_score_threshold={settings.iforest_score_threshold}",
        f"gate_min_trailing_rate_lpm={settings.gate_min_rate_lpm}",
        f"persistence_samples_iforest={settings.persistence_for('iforest')}",
        f"persistence_samples_threshold={settings.persistence_for('threshold')}",
        f"close_clear_samples={settings.close_clear_samples}",
        f"window_samples={settings.window_samples}",
        f"interval_s={settings.interval_s}",
        f"exported_at={datetime.fromtimestamp(exported_at_ms / 1000).isoformat(timespec='seconds')}",
    ]
    return "# FuelSense session export; " + "; ".join(parts)


def session_csv(db, sess, settings, exported_at_ms: int) -> str:
    buf = io.StringIO()
    buf.write(settings_line(sess, settings, exported_at_ms) + "\n")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow([name for name, _ in COLUMNS])
    for row in queries.measurement_rows(db, sess["id"]):
        w.writerow(["" if (v := get(row)) is None else v for _, get in COLUMNS])
    return buf.getvalue()
