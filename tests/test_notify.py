"""Email alerts (app/notify.py): throttled to one email per 20 s, grouped, never
duplicated, never dropped, credentials kept out of logs and pages."""

import json
import logging
import re
import smtplib
import ssl
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import notify
from app.db import connect
from app.notify import GATHER_MS, MIN_INTERVAL_MS, MemoryTransport, Notifier, load_config

from .conftest import START_MS

PASSWORD = "s3cret-<pw>"


def write_cfg(app, **over):
    cfg = {"enabled": True, "driver": "smtp", "host": "mail.example.com", "port": 465, "encryption": "ssl",
           "username": "info@example.com", "password": PASSWORD, "from_address": "alerts@example.com",
           "from_name": "Shamwari alerts", "reply_to": "ops@example.com",
           "recipients": ["a@example.com", "b@example.com"], "dashboard_url": "http://192.168.1.5:5000"}
    cfg.update(over)
    Path(app.config["MAIL_CONFIG"]).write_text(json.dumps(cfg), encoding="utf-8")


@pytest.fixture
def mailer(app, clock):
    write_cfg(app)
    con = connect(app.config["DATABASE"])
    con.execute("INSERT INTO sessions (id, device_id, started_at_ms, config_version, calibration_version) "
                "VALUES ('S-1', 'node-t', ?, 'CFG-DEMO-1', 'CAL-DEMO-1')", (START_MS,))
    t = MemoryTransport()
    m = SimpleNamespace(app=app, clock=clock, con=con, t=t, n=Notifier.for_app(app, transport=t), sample=0)

    def raise_alert(method="threshold", at=None):
        m.sample += 1
        at = clock.now if at is None else at
        cur = con.execute(
            "INSERT INTO alerts (session_id, method, onset_sample, onset_at_ms, start_volume_l, last_volume_l, "
            "peak_score, peak_rate_lpm, threshold, status, raised_at_ms, config_version) "
            "VALUES ('S-1', ?, ?, ?, 15.0, 14.2, 2.4, 2.4, 1.2, 'open', ?, 'CFG-DEMO-1')",
            (method, m.sample, at - 2000, at))
        return cur.lastrowid

    m.raise_alert = raise_alert
    yield m
    con.close()


def ids_in(msg):
    return [int(i) for i in re.findall(r"/alerts/(\d+)", msg.get_body(preferencelist=("plain",)).get_content())]


def text_of(msg):
    return msg.get_body(preferencelist=("plain",)).get_content()


# ------------------------------------------------------------------ sending
def test_an_alert_is_emailed_once_after_a_short_gather(mailer):
    m = mailer
    assert m.n.tick() == "idle"  # switches email on; nothing queued yet
    aid = m.raise_alert()
    assert m.n.tick() == "waiting"  # waits for a companion alert
    m.clock.now += GATHER_MS
    assert m.n.tick() == "sent"
    (msg,) = m.t.sent
    assert "Unusual depletion – investigate" in msg["Subject"]
    assert msg["To"] == "a@example.com, b@example.com" and msg["Reply-To"] == "ops@example.com"
    assert msg["From"] == "Shamwari alerts <alerts@example.com>" and msg["Auto-Submitted"] == "auto-generated"
    assert ids_in(msg) == [aid] and "http://192.168.1.5:5000/alerts/" in text_of(msg)
    assert not re.search(r"(?i)theft|leak|stol", text_of(msg))  # F22: no cause is claimed
    for _ in range(5):
        m.clock.now += 30_000
        assert m.n.tick() == "idle"
    assert len(m.t.sent) == 1


def test_alerts_that_open_together_share_one_email(mailer):
    m = mailer
    m.n.tick()
    a = m.raise_alert("iforest")
    m.clock.now += 2000
    b = m.raise_alert("threshold")
    m.clock.now += 1000
    assert m.n.tick() == "sent"
    (msg,) = m.t.sent
    assert sorted(ids_in(msg)) == [a, b] and msg["Subject"].startswith("Shamwari: 2 alerts")


def test_a_burst_is_throttled_to_one_email_per_20_s_and_nothing_is_lost(mailer):
    m = mailer
    m.n.tick()
    raised, sends = [], []
    start = m.clock.now
    while m.clock.now < start + 120_000:
        if (m.clock.now - start) % 4000 == 0 and len(raised) < 15:
            raised.append(m.raise_alert("iforest" if len(raised) % 2 else "threshold"))
        if m.n.tick() == "sent":
            sends.append(m.clock.now)
        m.clock.now += 1000
    assert all(b - a >= MIN_INTERVAL_MS for a, b in zip(sends, sends[1:]))
    emailed = [i for msg in m.t.sent for i in ids_in(msg)]
    assert sorted(emailed) == sorted(raised)  # every alert exactly once
    assert 2 <= len(m.t.sent) <= 5


def test_history_is_never_emailed_when_email_is_switched_on(mailer):
    m = mailer
    old = [m.raise_alert(at=m.clock.now - 60_000) for _ in range(3)]
    assert m.n.tick() == "idle" and old
    # switched off, an alert, switched back on: that alert is not sent either
    notify.save_settings(m.app.config["MAIL_CONFIG"], enabled=False)
    assert m.n.tick() == "disabled"
    m.clock.now += 1000
    m.raise_alert()
    notify.save_settings(m.app.config["MAIL_CONFIG"], enabled=True)
    m.clock.now += 1000
    for _ in range(30):
        m.clock.now += 1000
        m.n.tick()
    assert m.t.sent == []
    m.raise_alert()
    m.clock.now += GATHER_MS
    assert m.n.tick() == "sent"


def test_failures_are_logged_retried_with_backoff_and_sent_once(mailer, caplog):
    m = mailer
    m.n.tick()
    aid = m.raise_alert()
    m.t.fail = smtplib.SMTPAuthenticationError(535, b"5.7.8 authentication failed")
    m.clock.now += GATHER_MS
    with caplog.at_level(logging.INFO, logger="shamwari.mail"):
        assert m.n.tick() == "failed"
        m.clock.now += MIN_INTERVAL_MS - 1000
        assert m.n.tick() == "waiting"
        m.clock.now += 1000
        assert m.n.tick() == "failed"  # second failure: the next wait doubles to 40 s
        m.t.fail = None
        m.clock.now += MIN_INTERVAL_MS
        assert m.n.tick() == "waiting"
        m.clock.now += MIN_INTERVAL_MS
        assert m.n.tick() == "sent"
    assert "SMTPAuthenticationError" in caplog.text and PASSWORD not in caplog.text
    (msg,) = m.t.sent
    assert ids_in(msg) == [aid]
    statuses = [r[0] for r in m.con.execute("SELECT status FROM email_batches ORDER BY id")]
    assert statuses == ["failed", "failed", "sent"]


def test_a_send_cut_off_by_a_restart_is_retried_under_the_same_message_id(mailer):
    m = mailer
    m.n.tick()
    aid = m.raise_alert()
    assert m.n.tick() == "waiting"  # queued
    m.clock.now += GATHER_MS
    cfg = m.n.config()
    msg = notify.build_alert_message(cfg, m.n._items([aid]), m.clock.now)
    assert m.n._claim(cfg, m.clock.now, "alerts", msg, [aid]) is not None  # ... and the process dies here
    restarted = Notifier.for_app(m.app, transport=m.t)
    m.clock.now += MIN_INTERVAL_MS
    assert restarted.tick() == "sent"
    (sent,) = m.t.sent
    assert sent["Message-ID"] == msg["Message-ID"] == notify.message_id_for([aid], cfg)
    assert m.con.execute("SELECT COUNT(*) FROM alert_emails WHERE sent_at_ms IS NOT NULL").fetchone()[0] == 1


def test_a_large_batch_lists_thirty_and_counts_the_rest(mailer):
    m = mailer
    m.n.tick()
    for i in range(40):
        m.raise_alert("iforest" if i % 2 else "threshold")
    m.clock.now += GATHER_MS
    assert m.n.tick() == "sent"
    (msg,) = m.t.sent
    assert len(ids_in(msg)) == notify.MAX_LISTED and "and 10 more" in text_of(msg)
    assert m.con.execute("SELECT COUNT(*) FROM alert_emails WHERE sent_at_ms IS NULL").fetchone()[0] == 0


def test_nothing_is_sent_without_recipients_or_when_switched_off(mailer):
    m = mailer
    write_cfg(m.app, recipients=[])
    assert m.n.tick() == "disabled" and "No recipients." in m.n.config().problems()
    write_cfg(m.app, enabled=False)
    assert m.n.tick() == "disabled"
    write_cfg(m.app, encryption="none")
    assert any("without encryption" in p for p in m.n.config().problems())


def test_log_driver_writes_the_email_to_the_mail_log(mailer, caplog):
    m = mailer
    write_cfg(m.app, driver="log")
    n = Notifier(m.app.config["DATABASE"], m.app.config["MAIL_CONFIG"], m.app.extensions["fuelsense"].store, m.clock)
    n.tick()
    m.raise_alert()
    m.clock.now += GATHER_MS
    with caplog.at_level(logging.INFO, logger="shamwari.mail"):
        assert n.tick() == "sent"
    assert "[log driver]" in caplog.text and "Unusual depletion" in caplog.text


# ------------------------------------------------------------------ credentials and transport
def test_password_comes_from_the_environment_when_set(app, monkeypatch):
    write_cfg(app)
    assert load_config(app.config["MAIL_CONFIG"]).password_source == "mail.json"
    monkeypatch.setenv(notify.PASSWORD_ENV, "from-env")
    cfg = load_config(app.config["MAIL_CONFIG"])
    assert cfg.password == "from-env" and cfg.password_source == notify.PASSWORD_ENV
    assert "from-env" not in json.dumps(cfg.public()) and "from-env" not in repr(cfg)


class FakeSMTP:
    calls = []

    def __init__(self, host, port, context=None, timeout=None):
        FakeSMTP.calls.append(("connect", host, port, context, timeout))

    def ehlo(self):
        pass

    def starttls(self, context=None):
        FakeSMTP.calls.append(("starttls", context))

    def login(self, user, password):
        FakeSMTP.calls.append(("login", user, password))

    def send_message(self, msg):
        FakeSMTP.calls.append(("send", msg["Subject"]))

    def quit(self):
        FakeSMTP.calls.append(("quit",))


@pytest.mark.parametrize("encryption,port", [("ssl", 465), ("tls", 587)])
def test_smtp_transport_verifies_the_certificate_before_signing_in(app, monkeypatch, encryption, port):
    write_cfg(app, encryption=encryption, port=port)
    FakeSMTP.calls = []
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    cfg = load_config(app.config["MAIL_CONFIG"])
    notify.SmtpTransport(cfg).send(notify.build_test_message(cfg, START_MS))
    kinds = [c[0] for c in FakeSMTP.calls]
    assert kinds == (["connect", "login", "send", "quit"] if encryption == "ssl"
                     else ["connect", "starttls", "login", "send", "quit"])
    context = FakeSMTP.calls[0][3] if encryption == "ssl" else FakeSMTP.calls[1][1]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert ("login", "info@example.com", PASSWORD) in FakeSMTP.calls


# ------------------------------------------------------------------ admin page
def test_admin_email_settings_keep_the_password_secret(app, signed_in):
    write_cfg(app, recipients=[])
    page = signed_in.get("/admin")
    assert page.status_code == 200 and b"Email alerts" in page.data
    assert PASSWORD.encode() not in page.data and b"password set" in page.data
    res = signed_in.post("/admin/mail", data={"csrf_token": "tok", "enabled": "on",
                                              "recipients": "x@example.com\ny@example.com, X@example.com",
                                              "dashboard_url": "http://10.0.0.2:5000/"})
    assert res.status_code == 302
    saved = json.loads(Path(app.config["MAIL_CONFIG"]).read_text(encoding="utf-8"))
    assert saved["password"] == PASSWORD and saved["host"] == "mail.example.com"
    assert saved["recipients"] == ["x@example.com", "y@example.com"] and saved["dashboard_url"] == "http://10.0.0.2:5000"


def test_admin_rejects_bad_addresses_and_header_injection(app, signed_in):
    write_cfg(app, recipients=["keep@example.com"])
    for bad in ("not-an-email", "a@example.com\r\nBcc: evil@example.net"):
        signed_in.post("/admin/mail", data={"csrf_token": "tok", "enabled": "on", "recipients": bad})
        assert load_config(app.config["MAIL_CONFIG"]).recipients == ["keep@example.com"]
    assert not notify.valid_email("a@example.com\nBcc: b@example.com")


def test_admin_test_email_respects_the_20_s_limit(app, signed_in, clock):
    write_cfg(app)
    first = signed_in.post("/admin/mail/test", data={"csrf_token": "tok"}, follow_redirects=True)
    assert b"Test email sent" in first.data
    again = signed_in.post("/admin/mail/test", data={"csrf_token": "tok"}, follow_redirects=True)
    assert b"try again in 20 s" in again.data
    clock.now += MIN_INTERVAL_MS
    third = signed_in.post("/admin/mail/test", data={"csrf_token": "tok"}, follow_redirects=True)
    assert b"Test email sent" in third.data


def test_viewers_cannot_change_email_settings(client, app):
    from .conftest import login

    write_cfg(app)
    login(client, "viewer", "viewer pass")
    assert client.post("/admin/mail", data={"csrf_token": "tok", "recipients": "z@example.com"}).status_code == 403
    assert client.post("/admin/mail/test", data={"csrf_token": "tok"}).status_code == 403
