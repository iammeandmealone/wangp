"""SaaS core auth: accounts, bearer tokens, opt-in enforcement, ownership.

Auth is opt-in (ANTWAN_REQUIRE_AUTH): with it off, every existing
single-tenant behavior is unchanged — these tests pin both modes.
"""

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.config as config
import app.db as db
from app.main import app


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _email(tag: str) -> str:
    return f"{tag}-{uuid.uuid4().hex[:8]}@example.com"


def _register(client, email, password="password123"):
    return client.post(
        "/api/auth/register", json={"email": email, "password": password}
    )


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _make_user(client, tag: str):
    r = _register(client, _email(tag))
    assert r.status_code == 201, r.text
    body = r.json()
    return body["user"], body["token"]


def test_register_login_me_flow(client):
    email = _email("flow")
    r = _register(client, email)
    assert r.status_code == 201, r.text
    body = r.json()
    token, user = body["token"], body["user"]
    assert user["email"] == email and isinstance(user["id"], int)

    me = client.get("/api/auth/me", headers=_bearer(token))
    assert me.status_code == 200 and me.json()["user"]["email"] == email

    login = client.post(
        "/api/auth/login", json={"email": email, "password": "password123"}
    )
    assert login.status_code == 200, login.text
    assert login.json()["user"]["id"] == user["id"]

    out = client.post("/api/auth/logout", headers=_bearer(token))
    assert out.status_code == 200

    # Second account is not admin (bootstrap rule: only the first is).
    _, token2 = _make_user(client, "second")
    me2 = client.get("/api/auth/me", headers=_bearer(token2)).json()["user"]
    assert me2["is_admin"] is False


def test_register_validation_duplicates_and_bad_login(client):
    email = _email("valid")
    assert _register(client, "not-an-email").status_code == 422
    assert _register(client, email, password="short").status_code == 422
    assert _register(client, email).status_code == 201
    assert _register(client, email).status_code == 409
    wrong = client.post(
        "/api/auth/login", json={"email": email, "password": "wrong-password"}
    )
    assert wrong.status_code == 401
    ghost = client.post(
        "/api/auth/login", json={"email": _email("ghost"), "password": "password123"}
    )
    assert ghost.status_code == 401


def test_jobs_isolation_between_users(client):
    user_a, token_a = _make_user(client, "jobsa")
    user_b, token_b = _make_user(client, "jobsb")
    job_a = db.create_job(prompt="a-job", user_id=user_a["id"])
    job_b = db.create_job(prompt="b-job", user_id=user_b["id"])

    ids_a = {
        j["id"]
        for j in client.get("/api/jobs", headers=_bearer(token_a)).json()["jobs"]
    }
    ids_b = {
        j["id"]
        for j in client.get("/api/jobs", headers=_bearer(token_b)).json()["jobs"]
    }
    assert job_a["id"] in ids_a and job_b["id"] not in ids_a
    assert job_b["id"] in ids_b and job_a["id"] not in ids_b

    assert (
        client.get(f"/api/jobs/{job_a['id']}", headers=_bearer(token_b)).status_code
        == 404
    )
    assert (
        client.get(f"/api/jobs/{job_a['id']}", headers=_bearer(token_a)).status_code
        == 200
    )


def test_created_job_is_stamped_with_owner(client):
    user, token = _make_user(client, "stamp")
    r = client.post(
        "/api/jobs",
        data={"prompt": "owned job", "mode": "text_to_video"},
        headers=_bearer(token),
    )
    assert r.status_code == 201, r.text
    job = db.get_job(r.json()["id"])
    assert job["user_id"] == user["id"]


def test_sessions_isolation(client):
    _, token_a = _make_user(client, "sessa")
    _, token_b = _make_user(client, "sessb")
    created = client.post(
        "/api/oris/sessions", json={"title": "a-chat"}, headers=_bearer(token_a)
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]

    list_b = client.get("/api/oris/sessions", headers=_bearer(token_b)).json()[
        "sessions"
    ]
    assert sid not in {s["id"] for s in list_b}
    assert (
        client.get(f"/api/oris/sessions/{sid}", headers=_bearer(token_b)).status_code
        == 404
    )
    assert (
        client.get(f"/api/oris/sessions/{sid}", headers=_bearer(token_a)).status_code
        == 200
    )


def test_require_auth_enforcement(client, monkeypatch):
    monkeypatch.setattr(config, "REQUIRE_AUTH", True)
    _, token = _make_user(client, "enforced")
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/jobs", headers=_bearer(token)).status_code == 200
    assert client.get("/api/auth/me").status_code == 401
    # Tampered and expired tokens are rejected too.
    assert client.get("/api/jobs", headers=_bearer(token + "x")).status_code == 401
    monkeypatch.setattr(config, "AUTH_TOKEN_TTL_SECONDS", -10)
    import app.auth as auth_mod

    expired = auth_mod.issue_token(1)
    assert client.get("/api/jobs", headers=_bearer(expired)).status_code == 401


def test_service_key_bypass_and_credentials_stay_service_only(client, monkeypatch):
    monkeypatch.setattr(config, "REQUIRE_AUTH", True)
    monkeypatch.setattr(config, "API_KEY", "svc-secret")
    _, token = _make_user(client, "svc")
    # Service key reads everything.
    assert (
        client.get("/api/jobs", headers={"X-API-Key": "svc-secret"}).status_code == 200
    )
    # A user token alone does NOT unlock platform endpoints (credentials).
    assert client.get("/api/credentials", headers=_bearer(token)).status_code == 401
    assert (
        client.get("/api/credentials", headers={"X-API-Key": "svc-secret"}).status_code
        == 200
    )
