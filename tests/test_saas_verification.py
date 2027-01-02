"""Email verification: signup mail, single-use tokens, optional enforcement.

Mirrors the password-reset machinery. Enforcement (login blocked until
verified) is opt-in via ANTWAN_REQUIRE_VERIFIED_EMAIL.
"""

import hashlib
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.auth as auth_mod
import app.config as config
import app.db as db
import app.mailer as mailer
from app.main import app


class _FakeSMTP:
    instances: list["_FakeSMTP"] = []

    def __init__(self, host, port, timeout=None):
        self.sent = []
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        pass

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
    monkeypatch.setattr(config, "SMTP_FROM", "no-reply@test.example")
    monkeypatch.setattr(config, "SMTP_USER", "")
    monkeypatch.setattr(config, "SMTP_TLS", False)
    monkeypatch.setattr(config, "SITE_URL", "https://studio.test")


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _register(client, tag="verify"):
    email = f"{tag}-{uuid.uuid4().hex[:8]}@example.com"
    r = client.post(
        "/api/auth/register", json={"email": email, "password": "password123"}
    )
    assert r.status_code == 201, r.text
    body = r.json()
    return body["user"], body["token"], email


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _mail_token(fake_smtp, index=0):
    msg = fake_smtp.instances[index].sent[0]
    return re.search(r"token=([A-Za-z0-9_-]+)", msg.get_content()).group(1), msg


def test_signup_mail_verifies_user_once(client, fake_smtp, smtp_on):
    user, token, _email = _register(client)
    assert user["is_verified"] is False
    assert len(fake_smtp.instances) == 1
    link_token, msg = _mail_token(fake_smtp)
    assert "Verify your Antwan email" in msg["Subject"]
    assert f"https://studio.test/verify-email?token={link_token}" in msg.get_content()

    r = client.post("/api/auth/verify-email", json={"token": link_token})
    assert r.status_code == 200, r.text
    me = client.get("/api/auth/me", headers=_auth(token)).json()["user"]
    assert me["is_verified"] is True

    reuse = client.post("/api/auth/verify-email", json={"token": link_token})
    assert reuse.status_code == 400  # single-use


def test_required_verified_blocks_login(client, monkeypatch):
    monkeypatch.setattr(config, "REQUIRE_VERIFIED_EMAIL", True)
    user, _token, email = _register(client, "enforced")
    blocked = client.post(
        "/api/auth/login", json={"email": email, "password": "password123"}
    )
    assert blocked.status_code == 401
    token = auth_mod.create_verification_token(user["id"])
    assert (
        client.post("/api/auth/verify-email", json={"token": token}).status_code == 200
    )
    ok = client.post(
        "/api/auth/login", json={"email": email, "password": "password123"}
    )
    assert ok.status_code == 200


def test_resend_only_for_unverified(client, fake_smtp, smtp_on):
    user, _token, email = _register(client, "resend")
    assert len(fake_smtp.instances) == 1

    r = client.post("/api/auth/resend-verification", json={"email": email})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert len(fake_smtp.instances) == 2

    link_token, _msg = _mail_token(fake_smtp, 0)
    assert (
        client.post("/api/auth/verify-email", json={"token": link_token}).status_code
        == 200
    )

    again = client.post("/api/auth/resend-verification", json={"email": email})
    assert again.status_code == 200
    assert len(fake_smtp.instances) == 2  # verified: no further mail

    ghost = client.post(
        "/api/auth/resend-verification",
        json={"email": f"ghost-{uuid.uuid4().hex[:8]}@example.com"},
    )
    assert ghost.status_code == 200
    assert len(fake_smtp.instances) == 2


def test_expired_verification_token_rejected(client):
    user, _token, _email = _register(client, "expired")
    raw = "manual-verify-" + uuid.uuid4().hex
    past = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    db.store_verification_token(
        user["id"], hashlib.sha256(raw.encode()).hexdigest(), past
    )
    r = client.post("/api/auth/verify-email", json={"token": raw})
    assert r.status_code == 400


def test_mailer_verification_link_unit(fake_smtp, smtp_on, monkeypatch):
    assert mailer.send_verification_email("dev@test.example", "tok42") is True
    msg = fake_smtp.instances[0].sent[0]
    assert "https://studio.test/verify-email?token=tok42" in msg.get_content()

    monkeypatch.setattr(config, "SMTP_HOST", "")
    assert mailer.send_verification_email("dev@test.example", "tok42") is False
