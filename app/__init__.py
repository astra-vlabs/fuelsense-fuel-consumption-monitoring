"""Shamwari — the FuelSense monitoring server (Flask + SQLite)."""

from __future__ import annotations

import secrets
import time
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, g, session

from fuelsense.settings import ConfigStore

from . import db as dbmod
from .broker import Broker
from .pipeline import Pipeline
from .security import csrf_protect, csrf_token

ROOT = Path(__file__).resolve().parent.parent


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_path=str(ROOT / "instance"), instance_relative_config=True)
    app.config.from_mapping(
        APP_NAME="Shamwari",
        DATABASE=str(ROOT / "instance" / "fuelsense.sqlite3"),
        MAIL_CONFIG=str(ROOT / "instance" / "mail.json"),  # SMTP settings + secret (git-ignored)
        CONFIG_DIR=str(ROOT / "config"),
        CLOCK=lambda: int(time.time() * 1000),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        STREAM_KEEPALIVE_S=15,
    )
    if test_config:
        app.config.update(test_config)

    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)
    if not app.config.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = _secret_key(Path(app.instance_path))

    con = dbmod.connect(app.config["DATABASE"])
    dbmod.init_db(con)
    con.close()

    store = ConfigStore(app.config["CONFIG_DIR"])
    broker = Broker()
    app.extensions["fuelsense"] = SimpleNamespace(store=store, broker=broker, pipeline=Pipeline(store, broker))

    app.teardown_appcontext(dbmod.close_db)

    @app.before_request
    def load_user():
        g.user = None
        uid = session.get("user_id")
        if uid is not None:
            g.user = dbmod.get_db().execute(
                "SELECT id, username, role FROM users WHERE id = ?", (uid,)).fetchone()

    app.before_request(csrf_protect)

    @app.context_processor
    def inject():
        cfg, cal = store.active()
        return {"csrf_token": csrf_token, "app_name": app.config["APP_NAME"],
                "active_config": cfg, "active_calibration": cal}

    from .filters import register_filters
    register_filters(app)

    from . import api_device, api_ui, auth, views
    app.register_blueprint(auth.bp)
    app.register_blueprint(api_device.bp)
    app.register_blueprint(api_ui.bp)
    app.register_blueprint(views.bp)

    @app.get("/healthz")
    def healthz():
        """Unauthenticated liveness check; ``instance`` tells this project folder apart from
        other copies on the same machine (the launcher uses it)."""
        return {"app": "shamwari", "instance": instance_id()}

    from .cli import register_cli
    register_cli(app)
    return app


def instance_id(root: Path = ROOT) -> str:
    import hashlib

    return hashlib.sha256(str(root.resolve()).lower().encode()).hexdigest()[:16]


def _secret_key(instance: Path) -> str:
    path = instance / "secret_key"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    key = secrets.token_hex(32)
    path.write_text(key, encoding="utf-8")
    return key


def services():
    from flask import current_app

    return current_app.extensions["fuelsense"]
