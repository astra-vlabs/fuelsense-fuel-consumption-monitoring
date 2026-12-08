"""First-run provisioning used by start.bat: every step is idempotent."""

import json

import pytest

from app import create_app
from app.db import connect
from app.provision import (
    SIM_DEVICE_ID,
    ProvisionError,
    ensure_admin,
    ensure_config,
    ensure_database,
    ensure_sim_device,
)
from app.security import check_device_key, check_password

from .conftest import ROOT


@pytest.fixture
def fresh(tmp_path, config_dirs):
    db = tmp_path / "fresh.sqlite3"
    app = create_app({"TESTING": True, "DATABASE": str(db), "SECRET_KEY": "x",
                      "CONFIG_DIR": str(config_dirs["demo"])})
    return app, tmp_path


def _one(app, sql, *args):
    con = connect(app.config["DATABASE"])
    try:
        return con.execute(sql, args).fetchone()
    finally:
        con.close()


def test_config_is_ready():
    assert ensure_config(ROOT).status == "ok"


def test_database_check(fresh):
    app, _ = fresh
    assert ensure_database(app, existed_before=False).status == "done"
    assert ensure_database(app, existed_before=True).status == "ok"


def test_admin_created_once_and_never_silently_reset(fresh):
    app, inst = fresh
    first, info = ensure_admin(app, inst)
    assert first.status == "done" and info["username"] == "admin" and info["password"]
    text = (inst / "admin_credentials.txt").read_text(encoding="utf-8")
    assert info["password"] in text
    hash_before = _one(app, "SELECT password_hash FROM users WHERE username = 'admin'")[0]
    again, info2 = ensure_admin(app, inst)
    assert again.status == "ok" and info2["password"] is None
    assert _one(app, "SELECT password_hash FROM users WHERE username = 'admin'")[0] == hash_before
    assert check_password(hash_before, info["password"])


def test_admin_reset_issues_a_new_password(fresh):
    app, inst = fresh
    _, info = ensure_admin(app, inst)
    reset, info2 = ensure_admin(app, inst, reset=True)
    assert reset.status == "done" and info2["password"] != info["password"]
    stored = _one(app, "SELECT password_hash FROM users WHERE username = 'admin'")[0]
    assert check_password(stored, info2["password"])


def test_sim_device_is_registered_once(fresh):
    app, inst = fresh
    assert ensure_sim_device(app, inst).status == "done"
    creds = json.loads((inst / "demo_device.json").read_text(encoding="utf-8"))
    row = _one(app, "SELECT key_hash, active FROM devices WHERE id = ?", SIM_DEVICE_ID)
    assert creds["device_id"] == SIM_DEVICE_ID and row["active"] and check_device_key(row["key_hash"], creds["key"])
    assert ensure_sim_device(app, inst).status == "ok"
    assert json.loads((inst / "demo_device.json").read_text(encoding="utf-8")) == creds


def test_stale_sim_credentials_are_replaced(fresh):
    app, inst = fresh
    (inst / "demo_device.json").write_text(json.dumps({"device_id": "gone", "key": "nope"}), encoding="utf-8")
    assert ensure_sim_device(app, inst).status == "done"
    assert json.loads((inst / "demo_device.json").read_text(encoding="utf-8"))["device_id"] == SIM_DEVICE_ID


def test_deactivated_sim_device_is_reported_not_overridden(fresh):
    app, inst = fresh
    ensure_sim_device(app, inst)
    con = connect(app.config["DATABASE"])
    con.execute("UPDATE devices SET active = 0 WHERE id = ?", (SIM_DEVICE_ID,))
    con.close()
    with pytest.raises(ProvisionError) as err:
        ensure_sim_device(app, inst)
    assert "--no-sim" in " ".join(err.value.hints)


def test_uno_devices_are_separate_and_stable(fresh):
    from app.provision import ensure_uno_devices

    app, inst = fresh
    first = ensure_uno_devices(app, inst)
    assert [r.status for r in first] == ["done", "done"]
    real = json.loads((inst / "uno_device.json").read_text(encoding="utf-8"))
    emu = json.loads((inst / "uno_emulator_device.json").read_text(encoding="utf-8"))
    assert (real["device_id"], emu["device_id"]) == ("uno-01", "uno-emu") and real["key"] != emu["key"]
    assert [r.status for r in ensure_uno_devices(app, inst)] == ["ok", "ok"]
    assert json.loads((inst / "uno_device.json").read_text(encoding="utf-8")) == real


def test_uno_credentials_file_for_another_device_is_not_reused(fresh):
    from app.provision import ensure_uno_devices

    app, inst = fresh
    ensure_sim_device(app, inst)  # a valid key, but for sim-01
    (inst / "uno_device.json").write_text((inst / "demo_device.json").read_text(encoding="utf-8"), encoding="utf-8")
    ensure_uno_devices(app, inst)
    assert json.loads((inst / "uno_device.json").read_text(encoding="utf-8"))["device_id"] == "uno-01"


def test_launcher_and_server_agree_on_the_instance_identity(fresh):
    import importlib.util

    app, _ = fresh
    spec = importlib.util.spec_from_file_location("launcher", ROOT / "tools" / "launcher.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    body = app.test_client().get("/healthz").get_json()
    assert body == {"app": "shamwari", "instance": launcher._instance_id()}
