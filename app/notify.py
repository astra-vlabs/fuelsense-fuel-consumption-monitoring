"""Email notifications for alerts.

Beyond the blueprint, whose evolution path lists "SMS or mobile alerts" (§10). The core
system still runs with no internet: email is optional, off until configured, and runs on
its own thread from the alerts table, so it can never slow or change processing (F35).

Rules:
- one email at most every 20 s (MIN_INTERVAL_MS). Alerts that open close together
  (the two methods often flag the same event seconds apart) wait GATHER_MS and share one
  email; anything raised while the slot is taken goes in the next one.
- every alert is queued durably (table alert_emails, one row per alert) and is never
  dropped by the throttle: an email lists up to MAX_LISTED alerts and counts the rest.
- no duplicates: an alert is marked sent in the same transaction that records the batch
  as delivered. A send cut off by a restart is retried with the same Message-ID (it
  hashes the alert ids), so receiving systems can drop the copy.
- failures are logged to instance/logs/mail.log and retried with exponential backoff.
- alerts raised before email was switched on are never sent, so enabling it never floods
  recipients with history.
- credentials live in instance/mail.json (git-ignored) or SHAMWARI_MAIL_PASSWORD; the
  password is never logged or shown, and is only ever sent over TLS with a verified
  certificate.
- wording is the alert's own, "Unusual depletion – investigate" (F22): no cause is claimed.
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
import smtplib
import ssl
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .db import connect, transaction

MIN_INTERVAL_MS = 20_000
GATHER_MS = 3_000
MAX_BACKOFF_MS = 15 * 60_000
MAX_LISTED = 30
MAX_RECIPIENTS = 20
SEND_TIMEOUT_S = 20
ALERT_TEXT = "Unusual depletion – investigate"  # F22: fixed, neutral wording
METHOD_NAMES = {"iforest": "Isolation Forest", "threshold": "Threshold baseline"}
PASSWORD_ENV = "SHAMWARI_MAIL_PASSWORD"
_EMAIL = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")

log = logging.getLogger("shamwari.mail")

TEMPLATE = {
    "enabled": False,
    "driver": "smtp",
    "host": "",
    "port": 465,
    "encryption": "ssl",
    "username": "",
    "password": "",
    "from_address": "",
    "from_name": "Shamwari alerts",
    "reply_to": "",
    "recipients": [],
    "dashboard_url": "",
    "min_interval_s": 20,
    "log_path": "instance/logs/mail.log",
}


def valid_email(addr: str) -> bool:
    return bool(_EMAIL.match(addr or "")) and len(addr) <= 254


# ------------------------------------------------------------------ configuration
@dataclass
class MailConfig:
    path: Path
    enabled: bool = False
    driver: str = "smtp"  # smtp | log
    host: str = ""
    port: int = 465
    encryption: str = "ssl"  # ssl (SMTPS, port 465) | tls (STARTTLS, port 587) | none (localhost only)
    username: str = ""
    password: str = field(default="", repr=False)
    password_source: str = ""
    from_address: str = ""
    from_name: str = "Shamwari alerts"
    reply_to: str = ""
    recipients: list = field(default_factory=list)
    dashboard_url: str = ""
    min_interval_s: float = 20
    log_path: str = "instance/logs/mail.log"
    error: str = ""  # the file could not be read

    @property
    def interval_ms(self) -> int:
        return max(MIN_INTERVAL_MS, int(self.min_interval_s * 1000))  # never more often than 20 s

    def problems(self) -> list[str]:
        """Why email cannot be sent with these settings (empty when it can)."""
        out = [self.error] if self.error else []
        if not self.enabled:
            out.append("Email alerts are switched off.")
        if not self.recipients:
            out.append("No recipients.")
        out += [f"Not an email address: {r}" for r in self.recipients if not valid_email(r)]
        if self.driver not in ("smtp", "log"):
            out.append(f"Unknown driver '{self.driver}' (smtp or log).")
        if self.driver == "smtp":
            if not self.host:
                out.append("No SMTP host.")
            if not valid_email(self.from_address):
                out.append("No valid From address.")
            if self.encryption not in ("ssl", "tls", "none"):
                out.append(f"Unknown encryption '{self.encryption}' (ssl or tls).")
            if self.encryption == "none" and self.username and self.host not in ("localhost", "127.0.0.1"):
                out.append("Refusing to send a password without encryption; use ssl or tls.")
        if self.reply_to and not valid_email(self.reply_to):
            out.append(f"Reply-To is not an email address: {self.reply_to}")
        return out

    @property
    def active(self) -> bool:
        return not self.problems()

    def public(self) -> dict:
        """Everything the admin page may show: never the password itself."""
        return {
            "enabled": self.enabled, "driver": self.driver, "host": self.host, "port": self.port,
            "encryption": self.encryption, "username": self.username,
            "password_set": bool(self.password), "password_source": self.password_source,
            "from_address": self.from_address, "from_name": self.from_name, "reply_to": self.reply_to,
            "recipients": list(self.recipients), "dashboard_url": self.dashboard_url,
            "interval_s": self.interval_ms / 1000, "log_path": self.log_path, "path": str(self.path),
            "problems": self.problems(), "active": self.active,
        }


def load_config(path: str | Path) -> MailConfig:
    path = Path(path)
    cfg = MailConfig(path=path)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("expected a JSON object")
        except (OSError, ValueError) as exc:
            cfg.error = f"{path.name} could not be read: {exc}"
            data = {}
        for key in TEMPLATE:
            if key in data and key != "password":
                setattr(cfg, key, data[key])
        if isinstance(cfg.recipients, str):
            cfg.recipients = re.split(r"[,;\s]+", cfg.recipients)
        cfg.recipients = [str(r).strip() for r in (cfg.recipients or []) if str(r).strip()]
        try:
            cfg.port = int(cfg.port or 0)
            cfg.min_interval_s = float(cfg.min_interval_s or 20)
        except (TypeError, ValueError):
            cfg.error = f"{path.name}: port and min_interval_s must be numbers"
        cfg.enabled = bool(cfg.enabled)
        cfg.encryption = str(cfg.encryption or "").lower()
        cfg.driver = str(cfg.driver or "").lower()
        if data.get("password"):
            cfg.password, cfg.password_source = str(data["password"]), path.name
    if os.environ.get(PASSWORD_ENV):
        cfg.password, cfg.password_source = os.environ[PASSWORD_ENV], PASSWORD_ENV
    return cfg


def save_settings(path: str | Path, **changes) -> None:
    """Update the editable settings, keeping everything else (the password included).
    Written to a temporary file and swapped in, so a crash never leaves half a file."""
    path = Path(path)
    data = dict(TEMPLATE)
    if path.exists():
        data.update(json.loads(path.read_text(encoding="utf-8")))
    data.update(changes)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    protect_file(path)


def protect_file(path: str | Path) -> None:
    """Best effort: only the current user (plus SYSTEM and Administrators on Windows) may
    read the file that holds the SMTP password."""
    path = Path(path)
    try:
        if sys.platform == "win32":
            user = os.environ.get("USERNAME")
            if os.environ.get("USERDOMAIN") and user:
                user = f"{os.environ['USERDOMAIN']}\\{user}"
            if not user:
                return
            # explicit access for this user, SYSTEM and Administrators first; only then
            # drop the inherited entries, so a failure can never lock the user out
            granted = subprocess.run(["icacls", str(path), "/grant:r", f"{user}:F", "*S-1-5-18:F", "*S-1-5-32-544:F"],
                                     capture_output=True, timeout=10, check=False)
            if granted.returncode == 0:
                subprocess.run(["icacls", str(path), "/inheritance:r"], capture_output=True, timeout=10, check=False)
            else:
                log.warning("could not restrict access to %s (icacls exit %s)", path, granted.returncode)
        else:
            os.chmod(path, 0o600)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("could not restrict access to %s: %s", path, exc)


def setup_logging(log_path: str | Path) -> None:
    """mail.log next to the other launcher logs, rotated at 1 MB."""
    log_path = Path(log_path)
    if any(getattr(h, "baseFilename", None) == str(log_path.resolve()) for h in log.handlers):
        return
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


# ------------------------------------------------------------------ transports
class SmtpTransport:
    """SMTPS (port 465) or STARTTLS (587), certificate verified, 20 s timeout."""

    def __init__(self, cfg: MailConfig):
        self.cfg = cfg

    def send(self, msg: EmailMessage) -> None:
        c = self.cfg
        context = ssl.create_default_context()
        if c.encryption == "ssl":
            server = smtplib.SMTP_SSL(c.host, c.port, context=context, timeout=SEND_TIMEOUT_S)
        else:
            server = smtplib.SMTP(c.host, c.port, timeout=SEND_TIMEOUT_S)
        try:
            if c.encryption == "tls":
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
            if c.username:
                server.login(c.username, c.password)
            server.send_message(msg)
        finally:
            try:
                server.quit()
            except (smtplib.SMTPException, OSError):
                server.close()

    def check(self) -> None:
        """Connect and sign in without sending anything."""
        c = self.cfg
        context = ssl.create_default_context()
        server = (smtplib.SMTP_SSL(c.host, c.port, context=context, timeout=SEND_TIMEOUT_S) if c.encryption == "ssl"
                  else smtplib.SMTP(c.host, c.port, timeout=SEND_TIMEOUT_S))
        try:
            if c.encryption == "tls":
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
            if c.username:
                server.login(c.username, c.password)
        finally:
            try:
                server.quit()
            except (smtplib.SMTPException, OSError):
                server.close()


class LogTransport:
    """driver "log": writes each email to the mail log instead of sending it."""

    def send(self, msg: EmailMessage) -> None:
        body = msg.get_body(preferencelist=("plain",))
        log.info("[log driver] To: %s | Subject: %s | Message-ID: %s\n%s", msg["To"], msg["Subject"],
                 msg["Message-ID"], body.get_content() if body else "")


class MemoryTransport:
    """For tests: keeps the messages; set .fail to an exception to simulate an outage."""

    def __init__(self):
        self.sent: list[EmailMessage] = []
        self.fail: Exception | None = None

    def send(self, msg: EmailMessage) -> None:
        if self.fail is not None:
            raise self.fail
        self.sent.append(msg)


def transport_for(cfg: MailConfig):
    return LogTransport() if cfg.driver == "log" else SmtpTransport(cfg)


# ------------------------------------------------------------------ the email itself
def _clock(ms, seconds=True) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%H:%M:%S" if seconds else "%H:%M")


def _date(ms) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%d %b %Y")


def _litres(v, digits) -> str:
    return "—" if v is None else f"{v:.{digits}f} L"


def _headers(msg: EmailMessage, cfg: MailConfig, subject: str, message_id: str) -> None:
    msg["Subject"] = subject
    msg["From"] = formataddr((cfg.from_name or "Shamwari", cfg.from_address or "shamwari@localhost"))
    msg["To"] = ", ".join(cfg.recipients)
    if cfg.reply_to:
        msg["Reply-To"] = cfg.reply_to
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = message_id
    msg["Auto-Submitted"] = "auto-generated"  # RFC 3834: auto-responders should not reply
    msg["X-Auto-Response-Suppress"] = "All"


def _domain(cfg: MailConfig) -> str:
    return (cfg.from_address.rpartition("@")[2] or "localhost").lower()


def message_id_for(alert_ids, cfg: MailConfig) -> str:
    digest = hashlib.sha256(",".join(str(i) for i in sorted(alert_ids)).encode()).hexdigest()[:24]
    return f"<shamwari-alerts-{digest}@{_domain(cfg)}>"


def build_alert_message(cfg: MailConfig, items: list[dict], now_ms: int) -> EmailMessage:
    """One email for one or more alerts. items: alert rows joined with their session,
    plus tank (name), digits (volume decimals) and link (evidence URL or None)."""
    items = sorted(items, key=lambda a: a["onset_at_ms"])
    listed, rest = items[:MAX_LISTED], items[MAX_LISTED:]
    n = len(items)
    tanks = sorted({f"{a['tank']} ({a['device_id']})" for a in items})
    first, last = items[0]["onset_at_ms"], items[-1]["onset_at_ms"]
    span = _clock(first) if first == last else f"{_clock(first)}–{_clock(last)}"
    if n == 1:
        a = items[0]
        subject = f"Shamwari: {ALERT_TEXT} · {METHOD_NAMES[a['method']]}, {_clock(a['onset_at_ms'], False)}"
    else:
        subject = f"Shamwari: {n} alerts · {ALERT_TEXT}"
    intro = (f"{n} alert{'s' if n != 1 else ''} on {', '.join(tanks)}, onset {span} on {_date(first)}.")

    def facts(a):
        change = None if a["last_volume_l"] is None else a["last_volume_l"] - a["start_volume_l"]
        status = a["status"]
        if status == "open":
            state = "still open"
        else:
            dur = round(((a["closed_at_ms"] or a["onset_at_ms"]) - a["onset_at_ms"]) / 1000)
            state = f"{status} after {dur} s"
        d = a["digits"]
        return [("Onset", f"{_clock(a['onset_at_ms'])}, {_date(a['onset_at_ms'])}"),
                ("Status", state),
                ("Start volume", _litres(a["start_volume_l"], d)),
                ("Change so far" if status == "open" else "Change", "—" if change is None else f"{change:+.{d}f} L"),
                ("Peak rate", f"{a['peak_rate_lpm']:.{max(2, d)}f} L/min"),
                ("Session", a["session_id"])]

    lines = [ALERT_TEXT, "", intro, ""]
    for a in listed:
        lines.append(f"* {METHOD_NAMES[a['method']]}")
        lines += [f"  {k}: {v}" for k, v in facts(a)]
        if a["link"]:
            lines.append(f"  Evidence: {a['link']}")
        lines.append("")
    if rest:
        lines += [f"... and {len(rest)} more. The Alerts page lists them all.", ""]
    footer = ("Shamwari reports unusual depletion only; it does not say why. Open the evidence to "
              "review the readings. Water-tank prototype (FuelSense), no vehicle connection.")
    versions = sorted({f"{a['config_version']} / {a['calibration_version']}" for a in items})
    lines += [footer, f"Configuration / calibration: {', '.join(versions)}.",
              f"At most one email every {cfg.interval_ms // 1000} s; alerts that arrive together are grouped."]

    e = html.escape
    cards = []
    for a in listed:
        rows = "".join(f'<tr><td style="padding:3px 16px 3px 0;color:#5b636b">{e(k)}</td>'
                       f'<td style="padding:3px 0;color:#15191d">{e(v)}</td></tr>' for k, v in facts(a))
        dot = "#00939c" if a["method"] == "iforest" else "#6250d6"
        link = (f'<a href="{e(a["link"])}" style="display:inline-block;margin-top:12px;padding:8px 14px;'
                f'border-radius:11px;background:#016a71;color:#ffffff;text-decoration:none;font-weight:500">'
                f'Open evidence</a>') if a["link"] else ""
        cards.append(
            f'<div style="margin:0 0 12px;padding:16px 20px;border-radius:20px;background:#fef1ef;'
            f'border:1px solid #f7c9c3">'
            f'<div style="font-weight:500;font-size:15px;margin-bottom:8px">'
            f'<span style="display:inline-block;width:10px;height:10px;border-radius:5px;background:{dot};'
            f'margin-right:8px"></span>{e(METHOD_NAMES[a["method"]])}</div>'
            f'<table style="border-collapse:collapse;font-size:14px">{rows}</table>{link}</div>')
    more = (f'<p style="color:#5b636b">… and {len(rest)} more. The Alerts page lists them all.</p>'
            if rest else "")
    page = (
        '<div style="background:#ffffff;padding:24px 16px">'
        '<div style="max-width:600px;margin:0 auto;font-family:Roboto,\'Segoe UI\',Arial,sans-serif;color:#15191d">'
        f'<div style="font-size:12px;color:#6b737b;letter-spacing:.02em">SHAMWARI · {e(", ".join(tanks))}</div>'
        f'<h1 style="margin:8px 0 4px;font-size:22px;line-height:28px;font-weight:500;color:#b42318">{e(ALERT_TEXT)}</h1>'
        f'<p style="margin:0 0 20px;color:#5b636b;font-size:14px">{e(intro)}</p>'
        + "".join(cards) + more +
        f'<p style="margin:20px 0 0;color:#6b737b;font-size:12px;line-height:18px">{e(footer)}<br>'
        f'Configuration / calibration: {e(", ".join(versions))}. At most one email every '
        f'{cfg.interval_ms // 1000} s; alerts that arrive together are grouped.</p></div></div>')

    msg = EmailMessage()
    _headers(msg, cfg, subject, message_id_for([a["id"] for a in items], cfg))
    msg.set_content("\n".join(lines))
    msg.add_alternative(page, subtype="html")
    return msg


def build_test_message(cfg: MailConfig, now_ms: int) -> EmailMessage:
    msg = EmailMessage()
    _headers(msg, cfg, "Shamwari: test email", f"<shamwari-test-{now_ms}@{_domain(cfg)}>")
    text = ("This is a test from Shamwari. Email alerts are set up: when the system raises "
            f"\"{ALERT_TEXT}\", the recipients below get an email, at most one every "
            f"{cfg.interval_ms // 1000} s.\n\nRecipients: {', '.join(cfg.recipients)}\n")
    msg.set_content(text)
    msg.add_alternative(
        '<div style="background:#ffffff;padding:24px 16px"><div style="max-width:600px;margin:0 auto;'
        'font-family:Roboto,\'Segoe UI\',Arial,sans-serif;color:#15191d">'
        '<h1 style="margin:0 0 8px;font-size:22px;font-weight:500">Shamwari test email</h1>'
        f'<p style="color:#5b636b">{html.escape(text)}</p></div></div>', subtype="html")
    return msg


# ------------------------------------------------------------------ the notifier
class Notifier:
    """Queues new alerts and sends them, throttled and grouped. tick() does one step and
    is what the tests drive; run() calls it every second on a background thread."""

    def __init__(self, database: str, config_path: str | Path, store, clock, transport=None,
                 base_url: str | None = None):
        self.database = str(database)
        self.config_path = Path(config_path)
        self.store = store
        self.clock = clock
        self.transport = transport  # None: from the config (smtp or log)
        self.base_url = base_url
        self._recovered = False
        self._local = threading.local()

    @classmethod
    def for_app(cls, app, transport=None, base_url=None):
        if transport is None and app.config.get("TESTING"):
            transport = MemoryTransport()  # tests never reach a real mail server
        return cls(app.config["DATABASE"], app.config["MAIL_CONFIG"], app.extensions["fuelsense"].store,
                   app.config["CLOCK"], transport, base_url)

    # --- helpers ----------------------------------------------------------------------
    @property
    def con(self):
        """One connection per thread: the background loop and an admin request (test email,
        status) each get their own; the sending slot is serialised by BEGIN IMMEDIATE."""
        con = getattr(self._local, "con", None)
        if con is None:
            con = self._local.con = connect(self.database)
        return con

    def config(self) -> MailConfig:
        return load_config(self.config_path)

    def _state(self, key, default=None):
        row = self.con.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def _set_state(self, key, value):
        self.con.execute("INSERT INTO app_state (key, value) VALUES (?, ?) "
                         "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, str(value)))

    def next_slot_ms(self, cfg: MailConfig) -> int:
        """Earliest time the next email may go: 20 s after the last attempt, longer after
        consecutive failures (20 s, 40 s, 80 s ... up to 15 min)."""
        rows = self.con.execute("SELECT created_at_ms, status FROM email_batches ORDER BY id DESC LIMIT 12").fetchall()
        if not rows:
            return 0
        failures = 0
        for r in rows:
            if r["status"] != "failed":
                break
            failures += 1
        wait = cfg.interval_ms if not failures else min(MAX_BACKOFF_MS, cfg.interval_ms * 2 ** (failures - 1))
        return rows[0]["created_at_ms"] + wait

    def _recover(self, now):
        """A batch still marked 'sending' was cut off (crash or restart) before delivery
        was confirmed. Release its alerts; the retry carries the same Message-ID."""
        if self._recovered:
            return
        self._recovered = True
        stuck = [r[0] for r in self.con.execute("SELECT id FROM email_batches WHERE status = 'sending'")]
        for bid in stuck:
            with transaction(self.con):
                self.con.execute("UPDATE email_batches SET status = 'failed', finished_at_ms = ?, error = ? "
                                 "WHERE id = ?", (now, "Interrupted before delivery was confirmed", bid))
                self.con.execute("UPDATE alert_emails SET batch_id = NULL WHERE batch_id = ? AND sent_at_ms IS NULL",
                                 (bid,))
            log.warning("batch %s was interrupted before delivery was confirmed; its alerts will be resent", bid)

    def _claim(self, cfg, now, kind, msg, alert_ids) -> int | None:
        """Take the sending slot atomically, so the background thread and an admin's test
        email can never both send inside the same 20 s."""
        with transaction(self.con):
            if now < self.next_slot_ms(cfg):
                return None
            cur = self.con.execute(
                "INSERT INTO email_batches (kind, created_at_ms, status, message_id, recipients, subject, alerts) "
                "VALUES (?, ?, 'sending', ?, ?, ?, ?)",
                (kind, now, msg["Message-ID"], ", ".join(cfg.recipients), str(msg["Subject"]), len(alert_ids)))
            bid = cur.lastrowid
            self.con.executemany("UPDATE alert_emails SET batch_id = ? WHERE alert_id = ? AND batch_id IS NULL "
                                 "AND sent_at_ms IS NULL", [(bid, a) for a in alert_ids])
        return bid

    def _deliver(self, cfg, bid, msg, now) -> tuple[bool, str]:
        transport = self.transport or transport_for(cfg)
        try:
            transport.send(msg)
        except Exception as exc:  # network, TLS, authentication, refused recipients ...
            err = f"{type(exc).__name__}: {exc}"[:500]
            with transaction(self.con):
                self.con.execute("UPDATE email_batches SET status = 'failed', finished_at_ms = ?, error = ? WHERE id = ?",
                                 (self.clock(), err, bid))
                self.con.execute("UPDATE alert_emails SET batch_id = NULL WHERE batch_id = ? AND sent_at_ms IS NULL",
                                 (bid,))
            log.error("batch %s not sent (%s); next attempt no earlier than %s", bid, err,
                      _clock(self.next_slot_ms(cfg)))
            return False, err
        done = self.clock()
        with transaction(self.con):
            self.con.execute("UPDATE email_batches SET status = 'sent', finished_at_ms = ? WHERE id = ?", (done, bid))
            self.con.execute("UPDATE alert_emails SET sent_at_ms = ? WHERE batch_id = ?", (done, bid))
        return True, ""

    def _items(self, ids) -> list[dict]:
        q = ("SELECT a.*, s.device_id, s.calibration_version FROM alerts a JOIN sessions s ON s.id = a.session_id "
             f"WHERE a.id IN ({','.join('?' * len(ids))})")
        cfg = self.config()
        base = (cfg.dashboard_url or self.base_url or "").rstrip("/")
        out = []
        for r in self.con.execute(q, ids):
            a = dict(r)
            try:
                cal = self.store.calibration(a["calibration_version"])
                a["tank"], a["digits"] = (cal.tank.get("name") or "Tank").split(" (")[0], 2 if cal.capacity_l <= 5 else 1
            except (OSError, ValueError, KeyError):
                a["tank"], a["digits"] = "Tank", 2
            a["link"] = f"{base}/alerts/{a['id']}" if base else None
            out.append(a)
        return out

    # --- the step ------------------------------------------------------------------------
    def tick(self) -> str:
        """One step: queue new alerts, then send one grouped email if the slot is free.
        Returns disabled | idle | waiting | sent | failed."""
        now = self.clock()
        self._recover(now)
        cfg = self.config()
        if not cfg.active:
            if self._state("mail_active") != "0":
                self._set_state("mail_active", "0")
                log.info("email alerts inactive: %s", " ".join(cfg.problems()))
            return "disabled"
        if self._state("mail_active") != "1":
            # switched on (again): only alerts raised from now on are emailed
            self._set_state("mail_watermark_ms", now)
            self._set_state("mail_active", "1")
            log.info("email alerts active: %d recipient(s) via %s", len(cfg.recipients),
                     "the mail log" if cfg.driver == "log" else f"{cfg.host}:{cfg.port} ({cfg.encryption})")
        watermark = int(self._state("mail_watermark_ms", now))
        # queued at the moment the alert was raised, so the gather window runs from the
        # event itself, however late this loop noticed it
        self.con.execute("INSERT OR IGNORE INTO alert_emails (alert_id, queued_at_ms) "
                         "SELECT id, raised_at_ms FROM alerts WHERE raised_at_ms >= ?", (watermark,))
        pending = self.con.execute("SELECT alert_id, queued_at_ms FROM alert_emails "
                                   "WHERE sent_at_ms IS NULL AND batch_id IS NULL ORDER BY queued_at_ms, alert_id"
                                   ).fetchall()
        if not pending:
            return "idle"
        if now < max(pending[0]["queued_at_ms"] + GATHER_MS, self.next_slot_ms(cfg)):
            return "waiting"
        ids = [r["alert_id"] for r in pending]
        msg = build_alert_message(cfg, self._items(ids), now)
        bid = self._claim(cfg, now, "alerts", msg, ids)
        if bid is None:
            return "waiting"
        ok, _ = self._deliver(cfg, bid, msg, now)
        if ok:
            log.info("batch %s sent: %d alert(s) to %d recipient(s), %s", bid, len(ids), len(cfg.recipients),
                     msg["Message-ID"])
        return "sent" if ok else "failed"

    def send_test(self) -> tuple[bool, str]:
        now = self.clock()
        self._recover(now)
        cfg = self.config()
        problems = [p for p in cfg.problems() if p != "Email alerts are switched off."]
        if problems:
            return False, " ".join(problems)
        wait = self.next_slot_ms(cfg) - now
        if wait > 0:
            return False, f"One email every {cfg.interval_ms // 1000} s: try again in {-(-wait // 1000)} s."
        msg = build_test_message(cfg, now)
        bid = self._claim(cfg, now, "test", msg, [])
        if bid is None:
            return False, "Another email is being sent; try again in a moment."
        ok, err = self._deliver(cfg, bid, msg, now)
        if ok:
            log.info("test email %s sent to %s", bid, ", ".join(cfg.recipients))
            return True, f"Test email sent to {', '.join(cfg.recipients)}."
        return False, f"Sending failed: {err}"

    def status(self) -> dict:
        cfg = self.config()
        now = self.clock()
        pending = self.con.execute("SELECT COUNT(*) FROM alert_emails WHERE sent_at_ms IS NULL").fetchone()[0]
        batches = [dict(r) for r in self.con.execute(
            "SELECT id, kind, created_at_ms, finished_at_ms, status, recipients, subject, alerts, error "
            "FROM email_batches ORDER BY id DESC LIMIT 8")]
        slot = self.next_slot_ms(cfg)
        return {"pending": pending, "batches": batches, "next_slot_ms": slot if slot > now else None}

    def run(self, stop: threading.Event, poll_s: float = 1.0) -> None:
        while not stop.is_set():
            try:
                self.tick()
            except Exception:  # never let the notifier thread die
                log.exception("notifier step failed")
                con, self._local.con = getattr(self._local, "con", None), None
                if con is not None:
                    con.close()
            stop.wait(poll_s)


def start_notifier(app, port: int | None = None) -> Notifier:
    """Called by run.py: the notifier only runs inside the real server."""
    cfg = load_config(app.config["MAIL_CONFIG"])
    setup_logging(Path(app.root_path).parent / cfg.log_path if not Path(cfg.log_path).is_absolute() else cfg.log_path)
    base = f"http://{_lan_ip() or 'localhost'}:{port}" if port else None
    notifier = Notifier.for_app(app, base_url=base)
    stop = threading.Event()
    threading.Thread(target=notifier.run, args=(stop,), name="mail-notifier", daemon=True).start()
    app.extensions["fuelsense"].notifier = notifier
    app.extensions["fuelsense"].notifier_stop = stop
    return notifier


def _lan_ip() -> str | None:
    """The address other machines on the network reach this laptop at (for the evidence
    links in emails); no packet is sent."""
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    except OSError:
        return None
    finally:
        s.close()


def notifier_for(app) -> Notifier:
    """The running notifier, or one for an admin action when none is running (tests, CLI)."""
    ext = app.extensions["fuelsense"]
    if getattr(ext, "notifier", None) is None:
        ext.notifier = Notifier.for_app(app)
    return ext.notifier


def summary(path: str | Path) -> str:
    """One line for the launcher."""
    cfg = load_config(path)
    if cfg.active:
        via = "the mail log (driver log)" if cfg.driver == "log" else f"{cfg.host}:{cfg.port}"
        return f"on, {len(cfg.recipients)} recipient{'s' if len(cfg.recipients) != 1 else ''} via {via}"
    return f"off ({' '.join(cfg.problems())} Set up on the Admin page.)"
