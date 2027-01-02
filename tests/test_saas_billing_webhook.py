"""Provider-neutral billing: checkout hand-off + signed webhooks.

Default (no ANTWAN_BILLING_WEBHOOK_SECRET): the original stub — subscribe
activates instantly and the webhook route 404s. With a provider
configured: subscribe records a pending row and returns a checkout URL;
only a correctly HMAC-signed payment.succeeded webhook activates Pro.
"""

import hashlib
import hmac
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.billing as billing
import app.config as config
import app.db as db
from app.main import app

SECRET = "whsec_test"


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def provider(monkeypatch):
    monkeypatch.setattr(config, "BILLING_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(
        config,
        "PAYMENT_CHECKOUT_URL",
        "https://pay.example/checkout?u={user_id}&p={plan}",
    )


def _register(client, tag):
    email = f"{tag}-{uuid.uuid4().hex[:8]}@example.com"
    r = client.post(
        "/api/auth/register", json={"email": email, "password": "password123"}
    )
    assert r.status_code == 201, r.text
    body = r.json()
    return body["user"], body["token"]


def _free_user(client, tag):
    _register(client, tag + "-first")
    user, token = _register(client, tag + "-second")
    assert user["is_admin"] is False
    return user, token


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _sign(body: bytes, secret=SECRET):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _webhook(client, event, secret=SECRET):
    body = json.dumps(event).encode()
    return client.post(
        "/api/billing/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Billing-Signature": _sign(body, secret),
        },
    )


def test_stub_default_unchanged(client):
    assert billing.provider_configured() is False
    user, token = _free_user(client, "stub")
    r = client.post(
        "/api/billing/subscribe", json={"plan": "pro"}, headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    snap = r.json()
    assert snap["plan"] == "pro" and snap["status"] == "active"
    assert not snap.get("checkout_url")
    # No provider configured: the webhook route does not exist.
    assert (
        _webhook(
            client, {"type": "payment.succeeded", "user_id": user["id"]}
        ).status_code
        == 404
    )


def test_checkout_pending_then_webhook_activates(client, provider, monkeypatch):
    monkeypatch.setattr(config, "REQUIRE_AUTH", True)
    user, token = _free_user(client, "prov")

    r = client.post(
        "/api/billing/subscribe", json={"plan": "pro"}, headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    snap = r.json()
    assert snap["status"] == "pending"
    assert snap["plan"] == "free"  # not paid yet: free limits still apply
    assert snap["limits"]["jobs_per_day"] == billing.PLANS["free"]["jobs_per_day"]
    assert snap["checkout_url"] == (
        f"https://pay.example/checkout?u={user['id']}&p=pro"
    )

    # Provider confirms (no user token on the call — signature is the auth).
    w = _webhook(
        client,
        {"type": "payment.succeeded", "user_id": user["id"], "plan": "pro"},
    )
    assert w.status_code == 200 and w.json()["ok"] is True, w.text

    after = client.get("/api/billing/subscription", headers=_auth(token)).json()
    assert after["plan"] == "pro" and after["status"] == "active"
    assert after["period_end"]

    actions = {e["action"] for e in db.list_audit(50)}
    assert "billing.checkout_started" in actions
    assert "billing.payment_succeeded" in actions


def test_bad_signature_rejected(client, provider):
    user, token = _free_user(client, "badsig")
    client.post("/api/billing/subscribe", json={"plan": "pro"}, headers=_auth(token))

    event = {"type": "payment.succeeded", "user_id": user["id"], "plan": "pro"}
    assert _webhook(client, event, secret="wrong-secret").status_code == 401
    body = json.dumps(event).encode()
    unsigned = client.post("/api/billing/webhook", content=body)
    assert unsigned.status_code == 401

    snap = client.get("/api/billing/subscription", headers=_auth(token)).json()
    assert snap["plan"] == "free" and snap["status"] == "pending"


def test_payment_failed_drops_pending(client, provider):
    user, token = _free_user(client, "failed")
    client.post("/api/billing/subscribe", json={"plan": "pro"}, headers=_auth(token))
    w = _webhook(
        client, {"type": "payment.failed", "user_id": user["id"], "plan": "pro"}
    )
    assert w.status_code == 200, w.text
    snap = client.get("/api/billing/subscription", headers=_auth(token)).json()
    assert snap["plan"] == "free" and snap["status"] == "expired"


def test_webhook_canceled_keeps_paid_until_period_end(client, provider):
    user, token = _free_user(client, "canceled")
    client.post("/api/billing/subscribe", json={"plan": "pro"}, headers=_auth(token))
    _webhook(
        client,
        {"type": "payment.succeeded", "user_id": user["id"], "plan": "pro"},
    )
    w = _webhook(
        client,
        {"type": "subscription.canceled", "user_id": user["id"], "plan": "pro"},
    )
    assert w.status_code == 200, w.text
    snap = client.get("/api/billing/subscription", headers=_auth(token)).json()
    assert snap["plan"] == "pro" and snap["status"] == "canceled"


def test_webhook_malformed_events(client, provider):
    user, _token = _free_user(client, "malformed")
    # Signed garbage JSON -> 422
    body = b"not json"
    r = client.post(
        "/api/billing/webhook",
        content=body,
        headers={"X-Billing-Signature": _sign(body)},
    )
    assert r.status_code == 422
    # Unknown user / unknown plan on a real event -> 400
    assert (
        _webhook(
            client,
            {"type": "payment.succeeded", "user_id": 999999, "plan": "pro"},
        ).status_code
        == 400
    )
    assert (
        _webhook(
            client,
            {"type": "payment.succeeded", "user_id": user["id"], "plan": "nope"},
        ).status_code
        == 400
    )
    # Unknown event types are acknowledged and ignored.
    w = _webhook(client, {"type": "something.else", "user_id": user["id"]})
    assert w.status_code == 200 and w.json()["ignored"] is True
