"""Public showcase: opted-in sharing, anonymous reads, wall listing.

A job is publicly visible only when its owner shared it AND it finished
successfully. Everything else stays owner-scoped (404, no leaks).
"""

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.auth as auth_mod
import app.config as config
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
    return r.json()["user"], r.json()["token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _finished_job(user_id, prompt="showcase me"):
    job = db.create_job(prompt=prompt, mode="text_to_video", user_id=user_id)
    out_dir = db.job_output_dir(job["id"])
    out_dir.mkdir(parents=True, exist_ok=True)
    clip = out_dir / "clip.mp4"
    clip.write_bytes(b"fake-mp4-bytes")
    db.update_job(job["id"], outputs=[str(clip)], status="succeeded")
    return db.get_job(job["id"])


def _share(client, token, job_id, public=True):
    return client.post(
        f"/api/jobs/{job_id}/share", json={"public": public}, headers=_auth(token)
    )


def test_share_unshare_public_lifecycle(client):
    user, token = _register(client, "show-life")
    job = _finished_job(user["id"])

    # Private by default: anonymous reads 404 everywhere.
    assert client.get(f"/api/public/jobs/{job['id']}").status_code == 404
    assert client.get(f"/api/public/jobs/{job['id']}/files/clip.mp4").status_code == 404

    r = _share(client, token, job["id"])
    assert r.status_code == 200 and r.json()["is_public"] is True

    pub = client.get(f"/api/public/jobs/{job['id']}")
    assert pub.status_code == 200, pub.text
    view = pub.json()
    assert view["prompt"] == "showcase me"
    assert view["outputs"] == ["clip.mp4"]
    assert "user_id" not in view and "settings" not in view

    f = client.get(f"/api/public/jobs/{job['id']}/files/clip.mp4")
    assert f.status_code == 200 and f.content == b"fake-mp4-bytes"

    assert _share(client, token, job["id"], public=False).status_code == 200
    assert client.get(f"/api/public/jobs/{job['id']}").status_code == 404


def test_wall_lists_only_shared_finished(client):
    user, token = _register(client, "show-wall")
    shared = _finished_job(user["id"], prompt="on the wall")
    private = _finished_job(user["id"], prompt="behind the wall")
    queued = db.create_job(prompt="not done", user_id=user["id"])  # queued
    _share(client, token, shared["id"])
    _share(client, token, queued["id"])  # shared but not finished

    wall = client.get("/api/public/jobs").json()["jobs"]
    ids = {j["id"] for j in wall}
    assert shared["id"] in ids
    assert private["id"] not in ids
    assert queued["id"] not in ids
    # Shared-but-queued also 404s on the detail route.
    assert client.get(f"/api/public/jobs/{queued['id']}").status_code == 404


def test_share_is_owner_only(client):
    owner, otoken = _register(client, "show-owner")
    _other, ttoken = _register(client, "show-other")
    job = _finished_job(owner["id"])
    assert _share(client, ttoken, job["id"]).status_code == 404
    assert client.get(f"/api/public/jobs/{job['id']}").status_code == 404


def test_public_file_traversal_blocked(client):
    user, token = _register(client, "show-trav")
    job = _finished_job(user["id"])
    _share(client, token, job["id"])
    r = client.get(f"/api/public/jobs/{job['id']}/files/..%2F..%2Fclip.mp4")
    assert r.status_code == 404


def test_public_surfaces_under_require_auth(client, monkeypatch):
    monkeypatch.setattr(config, "REQUIRE_AUTH", True)
    user, token = _register(client, "show-auth")
    job = _finished_job(user["id"])
    _share(client, token, job["id"])

    assert client.get("/api/jobs").status_code == 401  # owner API gated
    assert client.get("/api/public/jobs").status_code == 200  # showcase open
    assert client.get(f"/api/public/jobs/{job['id']}").status_code == 200
    assert client.get("/api/billing/plans").status_code == 200  # pricing open
    # Sharing itself stays an authenticated owner action.
    assert (
        client.post(f"/api/jobs/{job['id']}/share", json={"public": False}).status_code
        == 401
    )


def test_share_is_audited(client):
    user, token = _register(client, "show-audit")
    job = _finished_job(user["id"])
    _share(client, token, job["id"])
    admin = db.create_user(
        f"root-{uuid.uuid4().hex[:8]}@example.com", "hash", is_admin=True
    )
    atoken = auth_mod.issue_token(admin["id"])
    events = client.get("/api/admin/audit?limit=50", headers=_auth(atoken)).json()[
        "events"
    ]
    assert any(e["action"] == "job.shared" and e["target"] == job["id"] for e in events)


def _finished_job_with_model(user_id, model_type, prompt="model job"):
    job = db.create_job(
        prompt=prompt,
        mode="text_to_video",
        user_id=user_id,
        model_type=model_type,
    )
    out_dir = db.job_output_dir(job["id"])
    out_dir.mkdir(parents=True, exist_ok=True)
    clip = out_dir / "clip.mp4"
    clip.write_bytes(b"fake-mp4-bytes")
    db.update_job(job["id"], outputs=[str(clip)], status="succeeded")
    return db.get_job(job["id"])


def test_showcase_shows_friendly_model_name(client):
    user, token = _register(client, "show-model")
    h3 = _finished_job_with_model(user["id"], "minimax_h3_fl2va_pruned", "h3 clip")
    wan = _finished_job_with_model(user["id"], "t2v_2_2", "wan clip")
    custom = _finished_job_with_model(user["id"], "my_custom_v9", "custom clip")
    _share(client, token, h3["id"])
    _share(client, token, wan["id"])
    _share(client, token, custom["id"])

    # Friendly catalog title for display; raw id still rides along.
    # (Membership, not exact lists: the shared test DB holds other
    # tests' shared jobs too.)
    wall = {j["id"]: j for j in client.get("/api/public/jobs").json()["jobs"]}
    assert wall[h3["id"]]["model_name"] == "MiniMax H3 FL2VA Pruned"
    assert wall[h3["id"]]["model_type"] == "minimax_h3_fl2va_pruned"
    assert wall[wan["id"]]["model_name"] == "Wan 2.2 T2V"
    # Unknown/free-text ids pass through untouched.
    assert wall[custom["id"]]["model_name"] == "my_custom_v9"

    detail = client.get(f"/api/public/jobs/{wan['id']}").json()
    assert detail["model_name"] == "Wan 2.2 T2V"


def test_models_catalog_gated_under_require_auth(client, monkeypatch):
    # The catalog is studio-internal again (no public model pages):
    # anonymous reads 401 under REQUIRE_AUTH, signed-in reads work.
    monkeypatch.setattr(config, "REQUIRE_AUTH", True)
    assert client.get("/api/models").status_code == 401
    _user, token = _register(client, "cat-gated")
    r = client.get("/api/models", headers=_auth(token))
    assert r.status_code == 200, r.text
    ids = {m["model_type"] for m in r.json()["models"]}
    assert "minimax_h3_fl2va_pruned" in ids
    assert "t2v_2_2" in ids
