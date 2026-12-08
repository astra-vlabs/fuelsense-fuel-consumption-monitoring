"""Credential hashing and CSRF protection."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from functools import wraps

from flask import abort, current_app, g, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

# --- user passwords: salted, slow hash (werkzeug scrypt) ---------------------
hash_password = generate_password_hash
check_password = check_password_hash


# --- device keys ----------------------------------------------------------------
# Device keys are 32 random bytes, so a salted SHA-256 is enough to make a leaked
# database useless, and it keeps per-reading authentication well under a millisecond
# (the latency budget is tens of milliseconds for the whole software path).
def new_device_key() -> str:
    return secrets.token_urlsafe(32)


def hash_device_key(key: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.sha256((salt + key).encode()).hexdigest()
    return f"sha256${salt}${digest}"


def check_device_key(stored: str, key: str) -> bool:
    try:
        algo, salt, digest = stored.split("$")
    except ValueError:
        return False
    if algo != "sha256":
        return False
    return hmac.compare_digest(digest, hashlib.sha256((salt + key).encode()).hexdigest())


# --- CSRF -----------------------------------------------------------------------
def csrf_token() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def csrf_protect() -> None:
    """Before-request hook: every state-changing browser request carries the token,
    either as a form field or as the X-CSRF-Token header (fetch calls)."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if request.blueprint == "device":  # node endpoints authenticate with the device key
        return
    sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
        abort(400, description="Missing or invalid CSRF token.")


# --- sign-in --------------------------------------------------------------------
def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.get("user") is None:
            if request.path.startswith("/api/"):
                abort(401)
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if g.user["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def now_ms() -> int:
    return current_app.config["CLOCK"]()
