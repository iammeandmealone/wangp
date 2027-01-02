"""Auth hardening: per-email rate limits + token revocation on password change.

Rate limits are per (route, email) sliding windows; the tests shrink the
budgets via monkeypatch. Revocation relies on the v2 token's issued-at
compared (second granularity) against users.password_changed_at.
"""

import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.auth as auth_mod
from app.main import app


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _register(client, tag):
    email = f"{tag}-{uuid.uuid4().hex[:8]}@example.com"
    r = client.post(
        "/api/auth/register", json={"email": email, "password": "password123"}
    )
    assert r.status_code == 201, r.text
    body = r.json()
    return body["user"], body["token"], email


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_login_rate_limited(client, monkeypatch):
    monkeypatch.setitem(auth_mod.RATE_LIMITS, "login", 3)
    _user, _tok, email = _register(client, "rl-login")
    for _ in range(3):
        r = client.post(
            "/api/auth/login", json={"email": email, "password": "wrong-password"}
        )
        assert r.status_code == 401
    # Budget exhausted: even the right password is throttled now.
    blocked = client.post(
        "/api/auth/login", json={"email": email, "password": "password123"}
    )
    assert blocked.status_code == 429


def test_register_rate_limited(client, monkeypatch):
    monkeypatch.setitem(auth_mod.RATE_LIMITS, "register", 2)
    email = f"rl-reg-{uuid.uuid4().hex[:8]}@example.com"
    body = {"email": email, "password": "password123"}
    assert client.post("/api/auth/register", json=body).status_code == 201
    assert client.post("/api/auth/register", json=body).status_code == 409
    assert client.post("/api/auth/register", json=body).status_code == 429


def test_forgot_rate_limited(client, monkeypatch):
    monkeypatch.setitem(auth_mod.RATE_LIMITS, "forgot-password", 2)
    email = f"rl-forgot-{uuid.uuid4().hex[:8]}@example.com"
    for _ in range(2):
        r = client.post("/api/auth/forgot-password", json={"email": email})
        assert r.status_code == 200
    assert (
        client.post("/api/auth/forgot-password", json={"email": email}).status_code
        == 429
    )


def test_password_reset_revokes_old_tokens(client):
    user, token1, email = _register(client, "revoke")
    assert token1.startswith("v2.")
    assert client.get("/api/auth/me", headers=_auth(token1)).status_code == 200

    time.sleep(1.2)  # cross a second boundary for iat granularity
    reset_token = auth_mod.create_reset_token(email)
    r = client.post(
        "/api/auth/reset-password",
        json={"token": reset_token, "password": "brand-new-password"},
    )
    assert r.status_code == 200, r.text
    assert client.get("/api/auth/me", headers=_auth(token1)).status_code == 401

    login = client.post(
        "/api/auth/login", json={"email": email, "password": "brand-new-password"}
    )
    assert login.status_code == 200
    token2 = login.json()["token"]
    assert client.get("/api/auth/me", headers=_auth(token2)).status_code == 200


def test_v1_token_still_accepted(client):
    user, _tok, _email = _register(client, "v1compat")
    exp = int(auth_mod.time.time()) + 3600
    payload = f"v1.{user['id']}.{exp}"
    v1 = f"{payload}.{auth_mod._sign(payload)}"
    assert client.get("/api/auth/me", headers=_auth(v1)).status_code == 200
    # Tampered v2 payloads are still rejected.
    _u2, token2, _e2 = _register(client, "v2tamper")
    assert (
        client.get("/api/auth/me", headers=_auth(token2 + "x")).status_code == 401
    )
