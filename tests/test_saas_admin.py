"""Backend core logic: account lifecycle + admin surface + usage history.

Covers disable/enable (login and live tokens stop immediately), the
single-use hashed password-reset flow, admin-only user/plan management,
and per-day usage history.
"""

import hashlib
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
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


def _register(client, tag, password="password123"):
    email = f"{tag}-{uuid.uuid4().hex[:8]}@example.com"
    r = client.post(
        "/api/auth/register", json={"email": email, "password": password}
    )
    assert r.status_code == 201, r.text
    body = r.json()
    return body["user"], body["token"]


def _admin_token():
    admin = db.create_user(
        f"root-{uuid.uuid4().hex[:8]}@example.com", "hash", is_admin=True
    )
    return auth_mod.issue_token(admin["id"])


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_admin_users_and_overview(client):
    _user, _tok = _register(client, "adm-view")
    token = _admin_token()
    users = client.get("/api/admin/users", headers=_auth(token))
    assert users.status_code == 200, users.text
    assert any(u["email"] == _user["email"] for u in users.json()["users"])

    overview = client.get("/api/admin/overview", headers=_auth(token)).json()
    assert overview["users"] >= 1 and overview["admins"] >= 1

    # Non-admins and anonymous callers are refused.
    _u2, tok2 = _register(client, "adm-peek")
    assert client.get("/api/admin/users", headers=_auth(tok2)).status_code == 403
    assert client.get("/api/admin/users").status_code == 403


def test_admin_grant_plan(client):
    user, token = _register(client, "grant")
    admin = _admin_token()
    r = client.post(
        f"/api/admin/users/{user['id']}/plan",
        json={"plan": "pro"},
        headers=_auth(admin),
    )
    assert r.status_code == 200, r.text
    snap = client.get("/api/billing/subscription", headers=_auth(token)).json()
    assert snap["plan"] == "pro"

    bad = client.post(
        f"/api/admin/users/{user['id']}/plan",
        json={"plan": "gold"},
        headers=_auth(admin),
    )
    assert bad.status_code == 422
    ghost = client.post(
        "/api/admin/users/999999/plan", json={"plan": "pro"}, headers=_auth(admin)
    )
    assert ghost.status_code == 404


def test_disable_enable_cycle(client):
    user, token = _register(client, "toggle")
    admin = _admin_token()
    email = user["email"]

    r = client.post(f"/api/admin/users/{user['id']}/disable", headers=_auth(admin))
    assert r.status_code == 200 and r.json()["is_disabled"] is True

    login = client.post(
        "/api/auth/login", json={"email": email, "password": "password123"}
    )
    assert login.status_code == 401  # disabled accounts cannot log in
    me = client.get("/api/auth/me", headers=_auth(token))
    assert me.status_code == 401  # existing tokens stop working immediately

    client.post(f"/api/admin/users/{user['id']}/enable", headers=_auth(admin))
    login2 = client.post(
        "/api/auth/login", json={"email": email, "password": "password123"}
    )
    assert login2.status_code == 200
    assert client.get("/api/auth/me", headers=_auth(token)).status_code == 200


def test_password_reset_flow(client):
    user, _token = _register(client, "resetme")
    email = user["email"]

    # Forgot-password never enumerates accounts.
    for target in (email, "ghost-" + uuid.uuid4().hex[:8] + "@example.com"):
        r = client.post("/api/auth/forgot-password", json={"email": target})
        assert r.status_code == 200 and r.json() == {"ok": True}

    token = auth_mod.create_reset_token(email)
    assert token
    weak = client.post(
        "/api/auth/reset-password", json={"token": token, "password": "short"}
    )
    assert weak.status_code == 422

    done = client.post(
        "/api/auth/reset-password",
        json={"token": token, "password": "brand-new-password"},
    )
    assert done.status_code == 200, done.text
    old_login = client.post(
        "/api/auth/login", json={"email": email, "password": "password123"}
    )
    assert old_login.status_code == 401
    new_login = client.post(
        "/api/auth/login", json={"email": email, "password": "brand-new-password"}
    )
    assert new_login.status_code == 200

    reuse = client.post(
        "/api/auth/reset-password",
        json={"token": token, "password": "another-password-1"},
    )
    assert reuse.status_code == 400  # single-use


def test_expired_reset_token_rejected(client):
    user, _token = _register(client, "expired")
    raw = "manual-token-" + uuid.uuid4().hex
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    db.store_password_reset(
        user["id"], hashlib.sha256(raw.encode()).hexdigest(), past
    )
    r = client.post(
        "/api/auth/reset-password",
        json={"token": raw, "password": "brand-new-password"},
    )
    assert r.status_code == 400


def test_usage_history(client):
    _user, token = _register(client, "hist")
    created = client.post(
        "/api/jobs",
        data={"prompt": "counted job", "mode": "text_to_video"},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text

    r = client.get("/api/billing/usage-history?days=3", headers=_auth(token))
    assert r.status_code == 200, r.text
    days = r.json()["days"]
    assert len(days) == 3
    assert days[-1]["date"] == date.today().isoformat()
    assert days[-1]["jobs"] >= 1
    assert [d["date"] for d in days] == sorted(d["date"] for d in days)

    clamped = client.get(
        "/api/billing/usage-history?days=999", headers=_auth(token)
    ).json()
    assert len(clamped["days"]) == 90
    assert client.get("/api/billing/usage-history").status_code == 401
