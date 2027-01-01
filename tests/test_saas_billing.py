"""SaaS business logic: plans, subscriptions, usage quotas.

Quotas bite only for signed-in users (opt-in SaaS mode); anonymous /
service-key callers and instance admins stay unlimited, preserving the
single-tenant default.
"""

import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.billing as billing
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
    return body["user"], body["token"]


def _free_user(client, tag):
    """A guaranteed non-admin user (only the DB's first account is admin)."""
    _register(client, tag + "-first")
    user, token = _register(client, tag + "-second")
    assert user["is_admin"] is False
    return user, token


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _create_job(client, token):
    return client.post(
        "/api/jobs",
        data={"prompt": "billable job", "mode": "text_to_video"},
        headers=_auth(token),
    )


def test_free_snapshot_and_plans_catalog(client):
    _user, token = _free_user(client, "snap")
    r = client.get("/api/billing/subscription", headers=_auth(token))
    assert r.status_code == 200, r.text
    snap = r.json()
    assert snap["plan"] == "free" and snap["status"] == "free"
    assert snap["limits"]["jobs_per_day"] >= 1
    assert snap["usage"]["jobs_today"] == 0

    plans = client.get("/api/billing/plans").json()["plans"]
    keys = {p["key"] for p in plans}
    assert keys == {"free", "pro"}


def test_daily_job_quota_then_upgrade_relief(client, monkeypatch):
    _user, token = _free_user(client, "quota")
    monkeypatch.setitem(billing.PLANS["free"], "jobs_per_day", 1)
    monkeypatch.setitem(billing.PLANS["free"], "concurrent_jobs", 99)
    monkeypatch.setitem(billing.PLANS["pro"], "jobs_per_day", 5)
    monkeypatch.setitem(billing.PLANS["pro"], "concurrent_jobs", 99)

    assert _create_job(client, token).status_code == 201
    blocked = _create_job(client, token)
    assert blocked.status_code == 429
    assert "Daily video jobs" in blocked.json()["detail"]

    sub = client.post(
        "/api/billing/subscribe", json={"plan": "pro"}, headers=_auth(token)
    )
    assert sub.status_code == 200, sub.text
    assert sub.json()["plan"] == "pro" and sub.json()["status"] == "active"
    assert _create_job(client, token).status_code == 201


def test_cancel_keeps_plan_until_period_end(client):
    user, token = _free_user(client, "cancel")
    client.post(
        "/api/billing/subscribe", json={"plan": "pro"}, headers=_auth(token)
    )
    canceled = client.post("/api/billing/cancel", headers=_auth(token))
    assert canceled.status_code == 200
    assert canceled.json()["status"] == "canceled"
    assert canceled.json()["plan"] == "pro"  # paid until period_end

    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    db.upsert_subscription(user["id"], "pro", "canceled", past)
    snap = client.get("/api/billing/subscription", headers=_auth(token)).json()
    assert snap["plan"] == "free"


def test_oris_message_quota(client, monkeypatch):
    _user, token = _free_user(client, "orisq")
    monkeypatch.setitem(billing.PLANS["free"], "oris_messages_per_day", 1)
    session = client.post(
        "/api/oris/sessions", json={"title": "q"}, headers=_auth(token)
    )
    assert session.status_code == 201, session.text
    sid = session.json()["id"]
    first = client.post(
        f"/api/oris/sessions/{sid}/messages",
        data={"message": "hello", "context": "{}"},
        headers=_auth(token),
    )
    assert first.status_code == 200, first.text
    second = client.post(
        f"/api/oris/sessions/{sid}/messages",
        data={"message": "again", "context": "{}"},
        headers=_auth(token),
    )
    assert second.status_code == 429
    assert "Daily Oris messages" in second.json()["detail"]


def test_anonymous_bypass_and_billing_requires_user(client, monkeypatch):
    monkeypatch.setitem(billing.PLANS["free"], "jobs_per_day", 0)
    # Auth off (default): no token -> no quota, exactly like before SaaS.
    r = client.post(
        "/api/jobs", data={"prompt": "anon job", "mode": "text_to_video"}
    )
    assert r.status_code == 201, r.text
    # Billing endpoints themselves need an identity.
    assert client.get("/api/billing/subscription").status_code == 401
    _user, token = _free_user(client, "badplan")
    bad = client.post(
        "/api/billing/subscribe", json={"plan": "enterprise"}, headers=_auth(token)
    )
    assert bad.status_code == 422


def test_admin_is_unlimited(client, monkeypatch):
    monkeypatch.setitem(billing.PLANS["free"], "jobs_per_day", 0)
    admin = db.create_user(
        f"admin-{uuid.uuid4().hex[:8]}@example.com", "hash", is_admin=True
    )
    import app.auth as auth_mod

    token = auth_mod.issue_token(admin["id"])
    snap = client.get("/api/billing/subscription", headers=_auth(token)).json()
    assert snap["unlimited"] is True and snap["plan"] == "admin"
    assert _create_job(client, token).status_code == 201
