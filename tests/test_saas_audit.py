"""Audit log: security/account events recorded and admin-visible.

Covers recording at auth/billing/admin touchpoints, newest-first
ordering, the limit clamp, and admin-only access.
"""

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.auth as auth_mod
import app.db as db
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


def _admin_token():
    admin = db.create_user(
        f"root-{uuid.uuid4().hex[:8]}@example.com", "hash", is_admin=True
    )
    return auth_mod.issue_token(admin["id"]), admin


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _events(client, token, limit=100):
    r = client.get(f"/api/admin/audit?limit={limit}", headers=_auth(token))
    assert r.status_code == 200, r.text
    return r.json()["events"]


def test_auth_lifecycle_events_recorded(client):
    _user, token, email = _register(client, "audit-auth")
    admin_token, _admin = _admin_token()

    # Failed login is recorded against the attempted email (no user_id).
    client.post("/api/auth/login", json={"email": email, "password": "wrong-password"})
    client.post("/api/auth/login", json={"email": email, "password": "password123"})
    email_token = auth_mod.create_verification_token(_user["id"])
    client.post("/api/auth/verify-email", json={"token": email_token})

    events = [e for e in _events(client, admin_token) if e["actor_email"] == email]
    actions = {e["action"] for e in events}
    assert {
        "auth.register",
        "auth.login_failed",
        "auth.login",
        "auth.email_verified",
    } <= actions
    failed = next(e for e in events if e["action"] == "auth.login_failed")
    assert failed["user_id"] is None


def test_billing_and_admin_events_recorded(client):
    user, token, email = _register(client, "audit-bill")
    admin_token, admin = _admin_token()

    client.post("/api/billing/subscribe", json={"plan": "pro"}, headers=_auth(token))
    client.post(
        f"/api/admin/users/{user['id']}/plan",
        json={"plan": "pro"},
        headers=_auth(admin_token),
    )
    client.post(f"/api/admin/users/{user['id']}/disable", headers=_auth(admin_token))

    events = _events(client, admin_token)
    mine = [e for e in events if e["actor_email"] == email]
    assert any(
        e["action"] == "billing.subscribe" and e["target"] == "pro" for e in mine
    )
    grants = [e for e in events if e["action"] == "admin.plan_grant"]
    assert grants and grants[0]["actor_email"] == admin["email"]
    assert grants[0]["target"] == email and grants[0]["detail"] == "pro"
    disables = [e for e in events if e["action"] == "admin.user_disabled"]
    assert disables and disables[0]["target"] == email


def test_password_change_and_reset_events(client):
    _user, token, email = _register(client, "audit-pw")
    admin_token, _admin = _admin_token()

    client.post(
        "/api/auth/change-password",
        json={"current_password": "password123", "new_password": "brand-new-password"},
        headers=_auth(token),
    )
    reset_token = auth_mod.create_reset_token(email)
    client.post(
        "/api/auth/reset-password",
        json={"token": reset_token, "password": "another-password-1"},
    )
    events = [e for e in _events(client, admin_token) if e["actor_email"] == email]
    actions = {e["action"] for e in events}
    assert {"auth.password_changed", "auth.password_reset"} <= actions


def test_audit_admin_only_ordering_and_limit(client):
    _user, token, _email = _register(client, "audit-ord")
    admin_token, _admin = _admin_token()
    client.post("/api/auth/login", json={"email": _email, "password": "password123"})

    assert client.get("/api/admin/audit", headers=_auth(token)).status_code == 403
    assert client.get("/api/admin/audit").status_code == 403

    newest = _events(client, admin_token, limit=1)
    assert len(newest) == 1 and newest[0]["action"] == "auth.login"
    clamped = _events(client, admin_token, limit=99999)
    assert len(clamped) <= 500
