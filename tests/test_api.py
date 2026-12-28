"""End-to-end test with the fake pipeline (no GPU / no WanGP needed).

Run: pip install -r backend/requirements.txt pytest httpx
     python -m pytest tests/ -q
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "fake")
os.environ.setdefault("WANGP_FAKE_SECONDS", "1")
os.environ.setdefault("DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test"))

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402


def wait_for(client, job_id, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"succeeded", "failed", "cancelled"}:
            return job
        time.sleep(0.2)
    raise AssertionError("job did not finish in time")


def test_health_and_text_to_video():
    with TestClient(app) as client:
        assert client.get("/api/health").json()["mode"] == "fake"
        r = client.post("/api/jobs", data={
            "mode": "text_to_video", "prompt": "a cat on the moon",
            "model_type": "ltx2_22B_distilled",
        })
        assert r.status_code == 201, r.text
        job = wait_for(client, r.json()["id"])
        assert job["status"] == "succeeded", job
        assert job["output_names"], job
        f = client.get(f"/api/jobs/{job['id']}/files/{job['output_names'][0]}")
        assert f.status_code == 200 and len(f.content) > 0


def test_video_recreate_copies_reference_in_fake_mode():
    with TestClient(app) as client:
        r = client.post("/api/jobs", data={
            "mode": "video_recreate", "prompt": "same motion, neon night",
        }, files=[("files", ("ref.mp4", b"\x00\x00fake-mp4-bytes", "video/mp4"))])
        assert r.status_code == 201, r.text
        job = wait_for(client, r.json()["id"])
        assert job["status"] == "succeeded", job
        assert job["output_names"][0].endswith(".mp4")


def test_validation():
    with TestClient(app) as client:
        # recreate without a video must be rejected
        r = client.post("/api/jobs", data={"mode": "video_recreate", "prompt": "x"})
        assert r.status_code == 422
        # bad extension
        r = client.post("/api/jobs", data={"mode": "text_to_video", "prompt": "x"},
                        files=[("files", ("evil.exe", b"x", "application/octet-stream"))])
        assert r.status_code == 422
        assert client.get("/api/jobs/nope").status_code == 404
        # path traversal on file download
        assert client.get("/api/jobs/x/files/..%2F..%2Fsecret").status_code == 404
