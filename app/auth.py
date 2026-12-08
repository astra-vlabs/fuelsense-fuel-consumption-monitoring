"""User sign-in (F23)."""

from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for

from . import services
from .db import get_db
from .security import check_password

bp = Blueprint("auth", __name__)


def _page(username: str, status: int = 200):
    from .api_ui import calibration_payload

    store = services().store
    cal = calibration_payload(store.calibration(store.active()[1]))
    return render_template("login.html", username=username, calibration=cal), status


def _safe_next(target: str | None) -> str:
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return url_for("views.dashboard")


@bp.route("/login", methods=("GET", "POST"))
def login():
    if g.user is not None:
        return redirect(url_for("views.dashboard"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = get_db().execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if user is None or not check_password(user["password_hash"], password):
            flash("Incorrect username or password.", "error")
            return _page(username, 401)
        csrf = session.get("csrf")
        session.clear()
        if csrf:
            session["csrf"] = csrf
        session["user_id"] = user["id"]
        return redirect(_safe_next(request.form.get("next")))
    return _page("")


@bp.route("/logout", methods=("POST",))
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
