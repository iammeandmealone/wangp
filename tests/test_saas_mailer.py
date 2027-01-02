"""Password-reset email delivery: stdlib SMTP mailer + endpoint loop.

SMTP is faked at the smtplib boundary; the forgot -> email -> reset ->
login round trip runs against the real API and DB.
"""

import re
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.config as config
import app.mailer as mailer
from app.main import app


class _FakeSMTP:
    instances: list["_FakeSMTP"] = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port
        self.tls = False
        self.login_args = None
        self.sent = []
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        self.tls = True

    def login(self, user, password):
        self.login_args = (user, password)

    def send_message(self, msg):
        self.sent.append(msg)


@pytest.fixture()
def fake_smtp(monkeypatch):
    _FakeSMTP.instances.clear()
    monkeypatch.setattr("smtplib.SMTP", _FakeSMTP)
    return _FakeSMTP


@pytest.fixture()
def smtp_on(monkeypatch):
    monkeypatch.setattr(config, "SMTP_HOST", "smtp.test")
    monkeypatch.setattr(config, "SMTP_PORT", 2525)
    monkeypatch.setattr(config, "SMTP_FROM", "no-reply@test.example")
    monkeypatch.setattr(config, "SMTP_USER", "mailer")
    monkeypatch.setattr(config, "SMTP_PASSWORD", "secret")
    monkeypatch.setattr(config, "SMTP_TLS", True)
    monkeypatch.setattr(config, "SITE_URL", "https://studio.test")


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def test_unconfigured_sends_nothing(fake_smtp, monkeypatch):
    monkeypatch.setattr(config, "SMTP_HOST", "")
    monkeypatch.setattr(config, "SMTP_FROM", "")
    assert mailer.send_password_reset("a@b.example", "tok") is False
    assert fake_smtp.instances == []


def test_send_builds_reset_link(fake_smtp, smtp_on):
    assert mailer.send_password_reset("dev@test.example", "abc123") is True
    assert len(fake_smtp.instances) == 1
    server = fake_smtp.instances[0]
    assert (server.host, server.port) == ("smtp.test", 2525)
    assert server.tls is True
    assert server.login_args == ("mailer", "secret")
    assert len(server.sent) == 1
    msg = server.sent[0]
    assert msg["To"] == "dev@test.example"
    assert msg["From"] == "no-reply@test.example"
    assert "Antwan" in msg["Subject"]
    body = msg.get_content()
    assert "https://studio.test/reset-password?token=abc123" in body


def test_smtp_failure_is_swallowed(fake_smtp, smtp_on, monkeypatch):
    def boom(*a, **kw):
        raise OSError("connection refused")

    monkeypatch.setattr("smtplib.SMTP", boom)
    assert mailer.send_password_reset("dev@test.example", "abc123") is False


def test_forgot_email_reset_loop(client, fake_smtp, smtp_on):
    email = f"loop-{uuid.uuid4().hex[:8]}@example.com"
    r = client.post(
        "/api/auth/register", json={"email": email, "password": "password123"}
    )
    assert r.status_code == 201, r.text

    forgot = client.post("/api/auth/forgot-password", json={"email": email})
    assert forgot.status_code == 200 and forgot.json() == {"ok": True}
    # Signup already mailed a verification link; the reset mail is the
    # later message addressed to the user with the reset subject.
    sent = [
        msg
        for server in fake_smtp.instances
        for msg in server.sent
        if msg["To"] == email and "Reset your Antwan password" in msg["Subject"]
    ]
    assert len(sent) == 1

    token = re.search(r"token=([A-Za-z0-9_-]+)", sent[0].get_content()).group(1)
    reset = client.post(
        "/api/auth/reset-password",
        json={"token": token, "password": "brand-new-password"},
    )
    assert reset.status_code == 200, reset.text
    login = client.post(
        "/api/auth/login", json={"email": email, "password": "brand-new-password"}
    )
    assert login.status_code == 200


def test_forgot_ghost_sends_no_mail(client, fake_smtp, smtp_on):
    r = client.post(
        "/api/auth/forgot-password",
        json={"email": f"ghost-{uuid.uuid4().hex[:8]}@example.com"},
    )
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert fake_smtp.instances == [] or all(not s.sent for s in fake_smtp.instances)
