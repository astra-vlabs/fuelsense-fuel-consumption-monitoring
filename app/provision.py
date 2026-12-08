"""Idempotent first-run provisioning for the one-click launcher (start.bat → tools/launcher.py).

Each step checks first and changes only what is missing, so it is safe to run on every
start: it never resets an existing password (unless asked), never re-keys a real
sensor node, and never deletes data.
"""

from __future__ import annotations

import json
import secrets
import warnings
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .db import connect
from .security import check_device_key, hash_device_key, hash_password, new_device_key

SIM_DEVICE_ID = "sim-01"
UNO_DEVICE = ("uno-01", "Arduino Uno node (USB)", "uno_device.json")
UNO_EMULATOR_DEVICE = ("uno-emu", "Emulated Uno node", "uno_emulator_device.json")
DEFAULT_CONFIG = "CFG-UNO-4"  # the final 9 cm bench tank; CFG-DEMO-1 is the original 20 L demo


@dataclass
class Result:
    status: str  # "ok": already in place · "done": created or repaired just now
    message: str


class ProvisionError(Exception):
    def __init__(self, message: str, hints: list[str] | tuple = ()):
        super().__init__(message)
        self.hints = list(hints)


# ------------------------------------------------------------------ configuration
def ensure_config(root: Path) -> Result:
    """An active, loadable frozen configuration, calibration and model."""
    from fuelsense.settings import ConfigStore

    store = ConfigStore(root / "config")
    status = "ok"
    if not (store.root / "active.json").exists():
        configs = sorted((store.root / "configs").glob("*.json")) if (store.root / "configs").exists() else []
        if configs:
            chosen = next((p for p in configs if p.stem == DEFAULT_CONFIG), configs[-1])
            data = json.loads(chosen.read_text(encoding="utf-8"))
            cal = data.get("calibration_version")
            if not cal:
                raise ProvisionError(f"Configuration {chosen.stem} does not name its calibration.",
                                     ["Run `python -m evaluation bootstrap --version CFG-DEMO-2` to build a fresh one."])
            store.set_active(chosen.stem, cal)
        else:
            from evaluation.__main__ import main as evaluation_main

            print("         No frozen configuration found; building the demo one (about a minute)...", flush=True)
            if evaluation_main(["bootstrap"]) != 0:
                raise ProvisionError("Building the demo configuration failed.", ["See the messages above."])
        status = "done"

    cfg, cal = store.active()
    try:
        store.settings(cfg)
        store.calibration(cal)
        from sklearn.exceptions import InconsistentVersionWarning

        with warnings.catch_warnings():
            # a model pickled by another scikit-learn version must not load quietly
            warnings.simplefilter("error", InconsistentVersionWarning)
            store.model(cfg)
    except FileNotFoundError as exc:
        raise ProvisionError(f"Configuration {cfg} is incomplete: {exc.filename} is missing.",
                             ["Restore the config folder from a backup, or build a new configuration with "
                              "`python -m evaluation bootstrap --version CFG-DEMO-2`."]) from exc
    except Exception as exc:  # unreadable JSON, version-mismatched model, ...
        raise ProvisionError(f"Configuration {cfg} could not be loaded: {exc}",
                             ["Run start.bat --repair to reinstall the pinned packages.",
                              "If that does not help, build a new configuration with "
                              "`python -m evaluation bootstrap --version CFG-DEMO-2`."]) from exc
    verb = "Activated" if status == "done" else "Configuration"
    return Result(status, f"{verb} {cfg} with calibration {cal}")


# ------------------------------------------------------------------ database
def ensure_database(app, existed_before: bool) -> Result:
    """The schema is created by create_app(); this confirms the file is healthy."""
    path = Path(app.config["DATABASE"])
    con = connect(path)
    try:
        check = con.execute("PRAGMA quick_check").fetchone()[0]
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        con.close()
    if check != "ok":
        raise ProvisionError(f"The database failed its integrity check ({check}).",
                             [f"Move {path} somewhere safe and run start.bat again to start a fresh database."])
    missing = {"devices", "users", "sessions", "measurements", "detector_outputs", "alerts"} - tables
    if missing:
        raise ProvisionError(f"The database is missing tables: {', '.join(sorted(missing))}.",
                             [f"Move {path} somewhere safe and run start.bat again."])
    if existed_before:
        return Result("ok", f"Database {path.name}")
    return Result("done", f"Created database {path.name}")


# ------------------------------------------------------------------ admin account
def ensure_admin(app, instance: Path, reset: bool = False) -> tuple[Result, dict]:
    """At least one admin account. A new or reset password is written to
    instance/admin_credentials.txt (instance/ is never committed)."""
    cred_file = instance / "admin_credentials.txt"
    con = connect(app.config["DATABASE"])
    try:
        admins = [r["username"] for r in con.execute("SELECT username FROM users WHERE role = 'admin' ORDER BY id")]
        if admins and not reset:
            return (Result("ok", f"Admin account '{admins[0]}'"),
                    {"username": admins[0], "password": None, "file": cred_file if cred_file.exists() else None})
        password = secrets.token_urlsafe(12)
        now = app.config["CLOCK"]()
        if admins:
            username = admins[0]
            con.execute("UPDATE users SET password_hash = ? WHERE username = ?", (hash_password(password), username))
            message = f"New password issued for '{username}'"
        else:
            taken = {r[0] for r in con.execute("SELECT username FROM users")}
            username = "admin" if "admin" not in taken else f"admin-{secrets.token_hex(2)}"
            con.execute("INSERT INTO users (username, password_hash, role, created_at_ms) VALUES (?, ?, 'admin', ?)",
                        (username, hash_password(password), now))
            message = f"Created admin account '{username}'"
    finally:
        con.close()
    cred_file.write_text(
        "Shamwari administrator sign-in\n"
        f"username: {username}\n"
        f"password: {password}\n"
        f"issued:   {datetime.now().isoformat(timespec='seconds')}\n\n"
        "Keep this somewhere safe and delete this file. Run `start.bat --reset-admin` for a new password.\n",
        encoding="utf-8",
    )
    return Result("done", message), {"username": username, "password": password, "file": cred_file}


# ------------------------------------------------------------------ email alerts
def ensure_mail_config(instance: Path) -> Result:
    """instance/mail.json holds the SMTP settings and password (git-ignored). A new install
    gets a template with email off; an existing file is never overwritten."""
    from .notify import TEMPLATE, summary

    path = instance / "mail.json"
    if not path.exists():
        path.write_text(json.dumps(TEMPLATE, indent=2) + "\n", encoding="utf-8")
        return Result("done", "Created instance/mail.json for email alerts (off until it is filled in)")
    return Result("ok", f"Email alerts {summary(path)}")


# ------------------------------------------------------------------ node credentials
def ensure_sim_device(app, instance: Path) -> Result:
    """Credentials for tools/simulate_node.py in instance/demo_device.json."""
    return ensure_device_credentials(app, instance, SIM_DEVICE_ID, "Simulated tank node", "demo_device.json",
                                     reuse_existing=True)


def ensure_uno_devices(app, instance: Path) -> list[Result]:
    """Credentials for the serial bridge: one device for the real Uno, one for the
    emulated board, so emulated sessions never mix with bench data."""
    return [ensure_device_credentials(app, instance, *UNO_DEVICE),
            ensure_device_credentials(app, instance, *UNO_EMULATOR_DEVICE)]


def ensure_device_credentials(app, instance: Path, device_id: str, name: str, filename: str,
                              reuse_existing: bool = False) -> Result:
    """A device and its key in instance/<filename>. The key lives only there and in the
    database hash, so a device whose file is missing can be re-keyed safely: the Uno
    itself never holds a key (the bridge does)."""
    cred_file = instance / filename
    con = connect(app.config["DATABASE"])
    try:
        if cred_file.exists():
            try:
                creds = json.loads(cred_file.read_text(encoding="utf-8"))
                file_id, file_key = creds["device_id"], creds["key"]
            except (ValueError, KeyError, TypeError):
                creds = None
            # reuse_existing: older installs keyed the simulator as another device (node-01)
            if creds and (reuse_existing or file_id == device_id):
                row = con.execute("SELECT * FROM devices WHERE id = ?", (file_id,)).fetchone()
                if row is not None and check_device_key(row["key_hash"], file_key):
                    if not row["active"]:
                        raise ProvisionError(f"The device '{file_id}' ({name}) has been deactivated.",
                                             ["Activate it on the Admin page, or start without that node "
                                              "(start.bat --no-sim / --no-uno)."])
                    return Result("ok", f"Device '{file_id}' ({name})")
        key = new_device_key()
        now = app.config["CLOCK"]()
        if con.execute("SELECT 1 FROM devices WHERE id = ?", (device_id,)).fetchone():
            con.execute("UPDATE devices SET key_hash = ?, active = 1 WHERE id = ?", (hash_device_key(key), device_id))
        else:
            con.execute("INSERT INTO devices (id, name, key_hash, active, created_at_ms) VALUES (?, ?, ?, 1, ?)",
                        (device_id, name, hash_device_key(key), now))
    finally:
        con.close()
    cred_file.write_text(json.dumps({"device_id": device_id, "key": key}, indent=2), encoding="utf-8")
    return Result("done", f"Registered device '{device_id}' ({name})")
