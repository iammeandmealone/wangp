"""Tests for our own Deepy agent (backend/app/deepy.py) with the fake pipeline."""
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
    raise AssertionError("job did not finish")


def new_session(client):
    r = client.post("/api/deepy/sessions", json={})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def send(client, sid, message, **kw):
    r = client.post(f"/api/deepy/sessions/{sid}/messages", data={"message": message, "context": "{}"}, **kw)
    assert r.status_code == 200, r.text
    return r.json()


def test_tools_and_health():
    with TestClient(app) as client:
        names = {t["name"] for t in client.get("/api/deepy/tools").json()["tools"]}
        assert names == {"plan_shots", "build_settings", "generate_video",
                         "generate_image", "check_job", "list_jobs"}
        h = client.get("/api/health").json()
        assert h["deepy"]["planner"] == "local"  # no DEEPY_LLM_MODEL in tests


def test_deepy_makes_a_video_job():
    with TestClient(app) as client:
        sid = new_session(client)
        out = send(client, sid, "Make a video of a cat walking on the moon, 5 seconds")
        steps = out["steps"]
        gen = [s for s in steps if s["tool"] == "generate_video"]
        assert gen and gen[0]["status"] == "queued" and gen[0]["job_id"], steps
        job = wait_for(client, gen[0]["job_id"])
        assert job["status"] == "succeeded", job
        assert job["mode"] == "text_to_video"
        assert job["video_length"] == 121  # 5s * 24fps + 1, parsed by the local planner
        # session persisted both messages
        saved = client.get(f"/api/deepy/sessions/{sid}").json()
        assert [m["role"] for m in saved["messages"]] == ["user", "assistant"]
        # follow-up in the same session: check that job
        out2 = send(client, sid, f"Check job {job['id']} status")
        chk = [s for s in out2["steps"] if s["tool"] == "check_job"][0]
        assert "succeeded" in chk["summary"], chk


def test_deepy_plans_shots_without_generating():
    with TestClient(app) as client:
        sid = new_session(client)
        before = len(client.get("/api/jobs").json()["jobs"])
        out = send(client, sid, "Plan a 3-shot storyboard for an ad about a coffee brand")
        plan = [s for s in out["steps"] if s["tool"] == "plan_shots"][0]
        assert plan["status"] == "done" and len(plan["shots"]) == 3, plan
        assert len(client.get("/api/jobs").json()["jobs"]) == before  # nothing queued


def test_deepy_recreate_needs_attached_video():
    with TestClient(app) as client:
        sid = new_session(client)
        out = send(client, sid, "Recreate this video as a rainy neon night scene")
        gen = [s for s in out["steps"] if s["tool"] == "generate_video"]
        assert gen and gen[0]["status"] == "needs_input", out["steps"]
        # with the video attached it queues a recreate job (fake mode copies it)
        out2 = send(client, sid, "Recreate this video as a rainy neon night scene",
                    files=[("files", ("ref.mp4", b"\x00\x00fake-mp4", "video/mp4"))])
        gen2 = [s for s in out2["steps"] if s["tool"] == "generate_video"][0]
        assert gen2["status"] == "queued", gen2
        job = wait_for(client, gen2["job_id"])
        assert job["mode"] == "video_recreate" and job["status"] == "succeeded", job


def test_deepy_local_planner_modes():
    from app.deepy import local_plan
    # image attached + animate -> image_to_video
    plan = local_plan("Animate this image, waves moving", [Path("/tmp/x.png")])
    params = [s["params"] for s in plan["steps"] if s["tool"] == "generate_video"][0]
    assert params["mode"] == "image_to_video"
    # unknown / empty-ish -> still a safe text_to_video plan, valid tools only
    plan = local_plan("hello there friend", [])
    assert all(s["tool"] in {"plan_shots", "build_settings", "generate_video",
                             "generate_image", "check_job", "list_jobs"} for s in plan["steps"])
