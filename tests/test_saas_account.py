"""Account self-management: change password / change email.

Change-password verifies the current password, revokes other sessions
(password_changed_at), and returns a fresh token. Change-email verifies
the current password, resets verification, and mails the new address.
"""

import re
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.auth as auth_mod
import app.config as config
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
    monkeypatch.setattr(config, "SMTP_HOST", "smtp.test")
    monkeypatch.setattr(config, "SMTP_FROM", "no-reply@test.example")
    monkeypatch.setattr(config, "SMTP_USER", "")
    monkeypatch.setattr(config, "SMTP_TLS", False)
    monkeypatch.setattr(config, "SITE_URL", "https://studio.test")
    return _FakeSMTP


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _register(client, tag="acct"):
    email = f"{tag}-{uuid.uuid4().hex[:8]}@example.com"
    r = client.post(
        "/api/auth/register", json={"email": email, "password": "password123"}
    )
    assert r.status_code == 201, r.text
    return r.json()["user"], r.json()["token"], email


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_change_password_flow(client):
    user, token1, email = _register(client)
    assert client.get("/api/auth/me", headers=_auth(token1)).status_code == 200

    wrong = client.post(
        "/api/auth/change-password",
        json={"current_password": "nope-nope", "new_password": "brand-new-password"},
        headers=_auth(token1),
    )
    assert wrong.status_code == 401
    short = client.post(
        "/api/auth/change-password",
        json={"current_password": "password123", "new_password": "short"},
        headers=_auth(token1),
    )
    assert short.status_code == 422

    time.sleep(1.2)  # cross a second boundary for iat revocation granularity
    changed = client.post(
        "/api/auth/change-password",
        json={"current_password": "password123", "new_password": "brand-new-password"},
        headers=_auth(token1),
    )
    assert changed.status_code == 200, changed.text
    token2 = changed.json()["token"]
    assert token2 != token1

    # Old token revoked; the fresh one works; only the new password logs in.
    assert client.get("/api/auth/me", headers=_auth(token1)).status_code == 401
    assert client.get("/api/auth/me", headers=_auth(token2)).status_code == 200
    old_login = client.post(
        "/api/auth/login", json={"email": email, "password": "password123"}
    )
    assert old_login.status_code == 401
    new_login = client.post(
        "/api/auth/login", json={"email": email, "password": "brand-new-password"}
    )
    assert new_login.status_code == 200


def test_change_password_requires_auth_and_is_rate_limited(client, monkeypatch):
    _user, token, _email = _register(client, "acct-rl")
    anon = client.post(
        "/api/auth/change-password",
        json={"current_password": "password123", "new_password": "brand-new-password"},
    )
    assert anon.status_code == 401

    monkeypatch.setitem(auth_mod.RATE_LIMITS, "change-password", 2)
    for _ in range(2):
        r = client.post(
            "/api/auth/change-password",
            json={
                "current_password": "wrong-password",
                "new_password": "brand-new-password",
            },
            headers=_auth(token),
        )
        assert r.status_code == 401
    blocked = client.post(
        "/api/auth/change-password",
        json={"current_password": "password123", "new_password": "brand-new-password"},
        headers=_auth(token),
    )
    assert blocked.status_code == 429


def test_change_email_flow(client, fake_smtp):
    user, token, email = _register(client, "acct-mail")
    other, _tok2, other_email = _register(client, "acct-other")
    new_email = f"moved-{uuid.uuid4().hex[:8]}@example.com"
    fake_smtp.instances.clear()

    wrong = client.post(
        "/api/auth/change-email",
        json={"current_password": "nope-nope", "new_email": new_email},
        headers=_auth(token),
    )
    assert wrong.status_code == 401
    taken = client.post(
        "/api/auth/change-email",
        json={"current_password": "password123", "new_email": other_email},
        headers=_auth(token),
    )
    assert taken.status_code == 409
    invalid = client.post(
        "/api/auth/change-email",
        json={"current_password": "password123", "new_email": "not-an-email"},
        headers=_auth(token),
    )
    assert invalid.status_code == 422

    changed = client.post(
        "/api/auth/change-email",
        json={"current_password": "password123", "new_email": new_email},
        headers=_auth(token),
    )
    assert changed.status_code == 200, changed.text
    updated = changed.json()["user"]
    assert updated["email"] == new_email and updated["is_verified"] is False

    # Verification mail went to the NEW address; following it verifies.
    assert len(fake_smtp.instances) == 1
    msg = fake_smtp.instances[0].sent[0]
    assert msg["To"] == new_email
    link_token = re.search(r"token=([A-Za-z0-9_-]+)", msg.get_content()).group(1)
    assert (
        client.post("/api/auth/verify-email", json={"token": link_token}).status_code
        == 200
    )
    me = client.get("/api/auth/me", headers=_auth(token)).json()["user"]
    assert me["email"] == new_email and me["is_verified"] is True

    # Old address no longer signs in; the new one does.
    assert (
        client.post(
            "/api/auth/login", json={"email": email, "password": "password123"}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/auth/login", json={"email": new_email, "password": "password123"}
        ).status_code
        == 200
    )
