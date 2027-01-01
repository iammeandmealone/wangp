"""Studio access key (WANGP_API_KEY): every /api route is gated, media works
through the session cookie, and queued-job cancel can't race a worker claim.

Run: python -m pytest tests/test_access.py -q
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")

from fastapi.testclient import TestClient  # noqa: E402
from app import access, config, db  # noqa: E402
from app.main import app  # noqa: E402

KEY = "test-secret-key-123"


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setattr(config, "API_KEY", KEY)
    # No `with`: skip the lifespan so the background worker can't claim jobs.
    return TestClient(app)


def _api_routes():
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/api/") or path == "/api/health":
            continue
        for method in sorted(getattr(route, "methods", set()) or {"GET"}):
            yield method, path.replace("{job_id}", "x").replace(
                "{filename}", "f.png"
            ).replace("{session_id}", "x").replace("{graph_id}", "x").replace(
                "{run_id}", "x"
            )


def test_every_api_route_requires_the_key(keyed):
    # One test over all routes (not one per route): reports every open route at once.
    open_routes = [
        f"{method} {path}"
        for method, path in sorted(set(_api_routes()))
        if keyed.request(method, path).status_code != 401
    ]
    assert not open_routes, f"open without a key: {open_routes}"


def test_health_stays_public_and_reports_auth(keyed):
    r = keyed.get("/api/health")
    assert r.status_code == 200
    assert r.json()["auth_required"] is True


def test_header_key_opens_the_api(keyed):
    assert keyed.get("/api/jobs").status_code == 401
    assert keyed.get("/api/jobs", headers={"X-API-Key": "wrong"}).status_code == 401
    assert keyed.get("/api/jobs", headers={"X-API-Key": KEY}).status_code == 200


def test_open_mode_when_no_key_is_configured(monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "")
    client = TestClient(app)
    assert client.get("/api/jobs").status_code == 200


def test_non_api_paths_are_not_gated(keyed):
    # The SPA shell and other non-API routes stay reachable; only /api/* is gated.
    assert keyed.get("/definitely-not-api").status_code != 401


def test_session_cookie_opens_media_reads_but_not_writes(keyed):
    assert keyed.post("/api/session").status_code == 401  # needs the header first
    r = keyed.post("/api/session", headers={"X-API-Key": KEY})
    assert r.status_code == 204
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
    assert KEY not in cookie  # the browser gets a digest, never the key

    token = access.session_token()
    keyed.cookies.set(access.SESSION_COOKIE, token)
    assert keyed.get("/api/jobs").status_code == 200  # GET via cookie: fine
    # Writes still need the header: a cookie alone must not mutate anything.
    assert keyed.post("/api/jobs/x/cancel").status_code == 401
    assert keyed.delete("/api/jobs/x").status_code == 401


def test_wrong_or_forged_cookie_is_rejected(keyed):
    keyed.cookies.set(access.SESSION_COOKIE, KEY)  # the raw key is not a cookie
    assert keyed.get("/api/jobs").status_code == 401
    keyed.cookies.set(access.SESSION_COOKIE, "0" * 64)
    assert keyed.get("/api/jobs").status_code == 401


def test_cancel_queued_job_is_conditional(monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "")
    job = db.create_job(mode="text_to_video", prompt="p", settings={})
    assert db.cancel_queued_job(job["id"]) is True
    assert db.get_job(job["id"])["status"] == "cancelled"
    # Already cancelled: a second conditional cancel does nothing.
    assert db.cancel_queued_job(job["id"]) is False


def test_cancel_after_worker_claim_does_not_overwrite_running(monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "")
    client = TestClient(app)  # still no `with`: no worker thread
    job = db.create_job(mode="text_to_video", prompt="p", settings={})
    claimed = db.claim_next_job()  # a worker takes it before the cancel lands
    assert claimed and claimed["id"] == job["id"]

    # The route read the job as queued before the claim; the conditional
    # cancel must refuse to overwrite the running row.
    assert db.cancel_queued_job(job["id"]) is False
    assert db.get_job(job["id"])["status"] == "running"

    r = client.post(f"/api/jobs/{job['id']}/cancel")
    assert r.status_code == 200
    assert db.get_job(job["id"])["status"] == "running"  # cancel is cooperative
    assert db.get_job(job["id"])["stage"] == "Cancelling..."
