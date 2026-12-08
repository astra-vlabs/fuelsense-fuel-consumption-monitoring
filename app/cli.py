"""Flask CLI commands: ``flask --app app <command>``."""

from __future__ import annotations

import json
import random
import secrets
from pathlib import Path

import click
from flask import current_app

from . import services
from .db import connect, init_db, transaction
from .security import hash_device_key, hash_password, new_device_key


def _db():
    return connect(current_app.config["DATABASE"])


def _add_device(db, device_id: str, name: str, now: int) -> str:
    key = new_device_key()
    with transaction(db):
        db.execute("INSERT INTO devices (id, name, key_hash, active, created_at_ms) VALUES (?, ?, ?, 1, ?)",
                   (device_id, name, hash_device_key(key), now))
    return key


def register_mail_cli(app):
    @app.cli.command("mail-check")
    def mail_check():
        """Connect and sign in to the SMTP server in instance/mail.json; sends nothing."""
        from .notify import SmtpTransport, load_config

        cfg = load_config(current_app.config["MAIL_CONFIG"])
        if cfg.driver != "smtp" or not cfg.host:
            raise click.ClickException("instance/mail.json has no SMTP server (driver smtp, host).")
        try:
            SmtpTransport(cfg).check()
        except Exception as exc:  # report, never print the password
            raise click.ClickException(f"{cfg.host}:{cfg.port} ({cfg.encryption}): {type(exc).__name__}: {exc}")
        click.echo(f"Signed in to {cfg.host}:{cfg.port} ({cfg.encryption}) as {cfg.username or 'anonymous'}. "
                   "Nothing was sent.")

    @app.cli.command("mail-test")
    def mail_test():
        """Send a test email to the configured recipients (counts towards the 20 s limit)."""
        from .notify import notifier_for, setup_logging

        setup_logging(Path(current_app.root_path).parent / "instance" / "logs" / "mail.log")
        ok, message = notifier_for(current_app._get_current_object()).send_test()
        if not ok:
            raise click.ClickException(message)
        click.echo(message)


def register_cli(app):
    register_mail_cli(app)
    @app.cli.command("init-db")
    def init_db_cmd():
        """Create the database tables (idempotent)."""
        db = _db()
        init_db(db)
        click.echo(f"database ready at {current_app.config['DATABASE']}")

    @app.cli.command("create-user")
    @click.argument("username")
    @click.option("--role", type=click.Choice(["admin", "viewer"]), default="viewer")
    @click.password_option()
    def create_user(username, role, password):
        """Create a sign-in account."""
        db = _db()
        db.execute("INSERT INTO users (username, password_hash, role, created_at_ms) VALUES (?, ?, ?, ?)",
                   (username, hash_password(password), role, current_app.config["CLOCK"]()))
        click.echo(f"created {role} {username}")

    @app.cli.command("add-device")
    @click.argument("device_id")
    @click.option("--name", default=None)
    def add_device(device_id, name):
        """Register a sensor node and print its key (shown once)."""
        key = _add_device(_db(), device_id, name or device_id, current_app.config["CLOCK"]())
        click.echo(f"device {device_id} registered\nkey: {key}\n(put both in the firmware's secrets.h)")

    @app.cli.command("demo-setup")
    @click.option("--password", default=None, help="admin password (random if omitted)")
    def demo_setup(password):
        """Create an admin account and a node-01 device for the simulator.

        Writes instance/demo_device.json (device id + key) so tools/simulate_node.py can
        authenticate without copying the key by hand. Local demo use only.
        """
        db = _db()
        now = current_app.config["CLOCK"]()
        password = password or secrets.token_urlsafe(9)
        if db.execute("SELECT 1 FROM users WHERE username = 'admin'").fetchone():
            db.execute("UPDATE users SET password_hash = ? WHERE username = 'admin'", (hash_password(password),))
        else:
            db.execute("INSERT INTO users (username, password_hash, role, created_at_ms) VALUES ('admin', ?, 'admin', ?)",
                       (hash_password(password), now))
        db.execute("DELETE FROM devices WHERE id = 'node-01' AND NOT EXISTS "
                   "(SELECT 1 FROM sessions WHERE device_id = 'node-01')")
        if db.execute("SELECT 1 FROM devices WHERE id = 'node-01'").fetchone():
            key = new_device_key()
            db.execute("UPDATE devices SET key_hash = ?, active = 1 WHERE id = 'node-01'", (hash_device_key(key),))
        else:
            key = _add_device(db, "node-01", "Demo tank node", now)
        path = Path(current_app.instance_path) / "demo_device.json"
        path.write_text(json.dumps({"device_id": "node-01", "key": key}, indent=2), encoding="utf-8")
        click.echo(f"admin password: {password}\ndevice node-01 key written to {path}")

    @app.cli.command("seed-history")
    @click.option("--sessions", "count", default=4, show_default=True)
    @click.option("--seed", default=7, show_default=True)
    def seed_history(count, seed):
        """Push simulated past sessions through the live pipeline (no HTTP), for demos."""
        from testbench.tank import simulate

        db = _db()
        if not db.execute("SELECT 1 FROM devices WHERE id = 'node-01'").fetchone():
            raise click.ClickException("run `flask --app app demo-setup` first")
        pipeline = services().pipeline
        rng = random.Random(seed)
        now = current_app.config["CLOCK"]()
        kinds = ["normal", "excessive", "refill", "dropout", "demo"]
        start = now - (count + 1) * 3 * 3_600_000
        for i in range(count):
            kind = kinds[i % len(kinds)]
            sim = simulate(f"history-{i}", kind, start, rng.randrange(1 << 30))
            sess = pipeline.start_session(db, "node-01", start - 1000, note=f"Simulated {kind} session")
            for rec in sim.records:
                code, body = pipeline.ingest(db, "node-01", {"session_id": sess["id"], **rec},
                                             rec["acquired_at_ms"] + rng.randint(15, 60))
                if code >= 400:
                    raise click.ClickException(f"ingest failed: {body}")
            last = sim.records[-1]["acquired_at_ms"]
            row = db.execute("SELECT * FROM sessions WHERE id = ?", (sess["id"],)).fetchone()
            pipeline.close_session(db, row, last + 2000)
            ref_dir = Path(current_app.root_path).parent / "data" / "reference"
            ref_dir.mkdir(parents=True, exist_ok=True)
            (ref_dir / f"{sess['id']}.json").write_text(json.dumps(
                {"session_id": sess["id"], "scenario": kind, "events": sim.reference_events}, indent=2),
                encoding="utf-8")
            click.echo(f"{sess['id']}: {kind}, {len(sim.records)} readings")
            start += 3 * 3_600_000
