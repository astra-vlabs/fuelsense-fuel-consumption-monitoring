import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from app.db import connect  # noqa: E402
from app.security import hash_device_key, hash_password  # noqa: E402

DEVICE_KEY = "test-device-key-0123456789abcdefghijklmnop"
DEVICE = {"X-Device-Id": "node-t", "X-Device-Key": DEVICE_KEY}
START_MS = 1_790_000_000_000


class Clock:
    def __init__(self):
        self.now = START_MS

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture(scope="session")
def config_dirs(tmp_path_factory):
    """Copies of config/ with a fixed active pair, so tests never depend on which
    configuration the project happens to have active."""
    def make(cfg, cal):
        d = tmp_path_factory.mktemp(cfg.lower())
        shutil.copytree(ROOT / "config", d, dirs_exist_ok=True)
        (d / "active.json").write_text(json.dumps({"config": cfg, "calibration": cal}), encoding="utf-8")
        return d
    return {"demo": make("CFG-DEMO-1", "CAL-DEMO-1"), "uno": make("CFG-UNO-1", "CAL-UNO-1")}


def _make_app(tmp_path, clock, config_dir):
    return create_app({
        "TESTING": True,
        "DATABASE": str(tmp_path / "test.sqlite3"),
        "SECRET_KEY": "test-secret",
        "CLOCK": clock,
        "STREAM_KEEPALIVE_S": 0.05,
        "CONFIG_DIR": str(config_dir),
        "MAIL_CONFIG": str(tmp_path / "mail.json"),
    })


@pytest.fixture
def uno_app(tmp_path, clock, config_dirs):
    app = _make_app(tmp_path, clock, config_dirs["uno"])
    con = connect(app.config["DATABASE"])
    con.execute("INSERT INTO users (username, password_hash, role, created_at_ms) VALUES ('admin', ?, 'admin', 0)",
                (hash_password("correct horse"),))
    con.execute("INSERT INTO devices (id, name, key_hash, active, created_at_ms) VALUES ('uno-01', 'Uno', ?, 1, 0)",
                (hash_device_key(DEVICE_KEY),))
    con.close()
    return app


@pytest.fixture
def app(tmp_path, clock, config_dirs):
    app = _make_app(tmp_path, clock, config_dirs["demo"])
    con = connect(app.config["DATABASE"])
    con.execute("INSERT INTO users (username, password_hash, role, created_at_ms) VALUES ('admin', ?, 'admin', 0)",
                (hash_password("correct horse"),))
    con.execute("INSERT INTO users (username, password_hash, role, created_at_ms) VALUES ('viewer', ?, 'viewer', 0)",
                (hash_password("viewer pass"),))
    con.execute("INSERT INTO devices (id, name, key_hash, active, created_at_ms) VALUES ('node-t', 'Test', ?, 1, 0)",
                (hash_device_key(DEVICE_KEY),))
    con.execute("INSERT INTO devices (id, name, key_hash, active, created_at_ms) VALUES ('node-off', 'Off', ?, 0, 0)",
                (hash_device_key(DEVICE_KEY),))
    con.close()
    return app


@pytest.fixture
def client(app):
    return app.test_client()


class Node:
    """Drives the device API like the firmware does."""

    def __init__(self, client, clock):
        self.client = client
        self.clock = clock
        self.session_id = None

    def start(self):
        res = self.client.post("/api/v1/sessions", json={}, headers=DEVICE)
        assert res.status_code == 201, res.json
        self.session_id = res.json["session_id"]
        return res.json

    def send(self, sample_id, acquired_at_ms, distance_cm, status="ok", **extra):
        self.clock.now = acquired_at_ms + 40
        body = {"session_id": self.session_id, "sample_id": sample_id, "acquired_at_ms": acquired_at_ms,
                "distance_cm": distance_cm, "sensor_status": status, **extra}
        return self.client.post("/api/v1/readings", json=body, headers=DEVICE)

    def send_records(self, records):
        for r in records:
            res = self.send(r["sample_id"], r["acquired_at_ms"], r["distance_cm"], r["sensor_status"])
            assert res.status_code == 201, res.json


@pytest.fixture
def node(client, clock):
    return Node(client, clock)


def login(client, username="admin", password="correct horse"):
    with client.session_transaction() as s:
        s["csrf"] = "tok"
    return client.post("/login", data={"username": username, "password": password, "csrf_token": "tok"})


@pytest.fixture
def signed_in(client):
    res = login(client)
    assert res.status_code == 302
    return client
