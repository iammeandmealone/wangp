"""Tests for Studio Agent — our own agent (backend/app/agent.py) with the fake pipeline."""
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
    r = client.post("/api/agent/sessions", json={})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def send(client, sid, message, **kw):
    r = client.post(f"/api/agent/sessions/{sid}/messages", data={"message": message, "context": "{}"}, **kw)
    assert r.status_code == 200, r.text
    return r.json()


def test_tools_and_health():
    with TestClient(app) as client:
        names = {t["name"] for t in client.get("/api/agent/tools").json()["tools"]}
        assert names == {"plan_shots", "build_settings", "generate_video",
                         "generate_image", "generate_series", "check_job", "list_jobs",
                         "list_models", "model_info", "validate_settings",
                         "inspect_media", "regenerate_job"}
        h = client.get("/api/health").json()
        assert h["agent"]["planner"] == "local"  # no AGENT_LLM_MODEL/DEEPY_LLM_MODEL in tests


def test_agent_makes_a_video_job():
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
        saved = client.get(f"/api/agent/sessions/{sid}").json()
        assert [m["role"] for m in saved["messages"]] == ["user", "assistant"]
        # follow-up in the same session: check that job
        out2 = send(client, sid, f"Check job {job['id']} status")
        chk = [s for s in out2["steps"] if s["tool"] == "check_job"][0]
        assert "succeeded" in chk["summary"], chk


def test_agent_plans_shots_without_generating():
    with TestClient(app) as client:
        sid = new_session(client)
        before = len(client.get("/api/jobs").json()["jobs"])
        out = send(client, sid, "Plan a 3-shot storyboard for an ad about a coffee brand")
        plan = [s for s in out["steps"] if s["tool"] == "plan_shots"][0]
        assert plan["status"] == "done" and len(plan["shots"]) == 3, plan
        assert len(client.get("/api/jobs").json()["jobs"]) == before  # nothing queued


def test_agent_recreate_needs_attached_video():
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


def test_agent_series_endpoint_queues_shots_in_order():
    with TestClient(app) as client:
        sid = new_session(client)
        r = client.post(f"/api/agent/sessions/{sid}/series", data={
            "topic": "a robot learning to surf", "shot_count": 3, "mode": "text_to_video",
            "style_prompt": "same robot, same cinematic style",
        })
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["series_id"] and len(body["shots"]) == 3, body
        jobs = []
        for shot in body["shots"]:
            job = wait_for(client, shot["job_id"])
            assert job["status"] == "succeeded", job
            jobs.append(job)
        assert {j["series_id"] for j in jobs} == {body["series_id"]}
        assert [j["shot_index"] for j in sorted(jobs, key=lambda j: j["shot_index"])] == [0, 1, 2]
        assert all(j["shot_count"] == 3 and "robot" in j["series_title"] for j in jobs)
        # series was recorded in the chat session
        saved = client.get(f"/api/agent/sessions/{sid}").json()
        assert "series" in saved["messages"][-1]["content"].lower()


def test_agent_series_recreate_needs_video():
    with TestClient(app) as client:
        sid = new_session(client)
        r = client.post(f"/api/agent/sessions/{sid}/series", data={
            "topic": "neon remake", "shot_count": 2, "mode": "video_recreate"})
        assert r.status_code == 422, r.text  # no reference video attached


def test_agent_chat_series_request():
    with TestClient(app) as client:
        sid = new_session(client)
        out = send(client, sid, "Make a series of 3 videos about a robot learning to surf")
        series = [s for s in out["steps"] if s["tool"] == "generate_series"]
        assert series and series[0]["status"] == "queued" and len(series[0].get("job_ids", [])) == 3, out["steps"]
        for jid in series[0]["job_ids"]:
            assert wait_for(client, jid)["series_id"] == series[0]["series_id"]


def test_agent_discovers_models_and_alias_paths_still_work():
    with TestClient(app) as client:
        # backward-compat alias routes (/api/deepy/*) still respond
        assert client.get("/api/deepy/tools").status_code == 200
        sid = new_session(client)
        out = send(client, sid, "Which models can recreate a video?")
        step = [s for s in out["steps"] if s["tool"] == "list_models"][0]
        ids = {m["model_type"] for m in step["models"]}
        assert {"bernini", "vace_14B", "minimax_h3_control_pruned"} <= ids, ids
        out2 = send(client, sid, "Tell me about the VACE model")
        info = [s for s in out2["steps"] if s["tool"] == "model_info"][0]
        assert info["status"] == "done" and info["model_type"] == "vace_14B", info


def test_agent_spoken_model_name_steers_generation():
    with TestClient(app) as client:
        sid = new_session(client)
        out = send(client, sid, "Use VACE to recreate this as a rainy neon night",
                   files=[("files", ("ref.mp4", b"\x00\x00fake-mp4", "video/mp4"))])
        gen = [s for s in out["steps"] if s["tool"] == "generate_video"][0]
        assert gen["status"] == "queued", gen
        job = wait_for(client, gen["job_id"])
        assert job["model_type"] == "vace_14B" and job["mode"] == "video_recreate", job
        # bare model name also steers mode: "use Bernini" -> recreate (needs video)
        out2 = send(client, sid, "Use Bernini to make it cinematic")
        gen2 = [s for s in out2["steps"] if s["tool"] == "generate_video"][0]
        assert gen2["status"] == "needs_input", gen2


def test_agent_templates_preflight_inspect_and_regenerate():
    with TestClient(app) as client:
        sid = new_session(client)
        # template + auto-preflight ride along on generation steps
        out = send(client, sid, "Use VACE to recreate this as a rainy neon night",
                   files=[("files", ("ref.mp4", b"\x00\x00fake-mp4", "video/mp4"))])
        gen = [s for s in out["steps"] if s["tool"] == "generate_video"][0]
        assert "VACE Edit" in gen["summary"], gen
        assert gen["preflight"]["ok"] is True and gen["preflight"]["template"] == "VACE Edit", gen
        first_job = wait_for(client, gen["job_id"])
        assert first_job["status"] == "succeeded", first_job

        # standalone preflight without the required reference video -> clear error, no job
        out_v = send(client, sid, "Validate settings for a VACE recreate video")
        val = [s for s in out_v["steps"] if s["tool"] == "validate_settings"][0]
        assert val["status"] == "error" and "reference video" in val["summary"], val
        assert val["preflight"]["template"] == "VACE Edit", val

        # inspect the finished result (media details in the summary)
        out_i = send(client, sid, "Inspect the latest result")
        ins = [s for s in out_i["steps"] if s["tool"] == "inspect_media"][0]
        assert ins["status"] == "done" and first_job["output_names"][0] in ins["summary"], ins

        # regenerate = a new take with a fresh seed, same job otherwise
        out_r = send(client, sid, "Regenerate the latest job with a new seed")
        reg = [s for s in out_r["steps"] if s["tool"] == "regenerate_job"][0]
        assert reg["status"] == "queued" and reg["job_id"] != first_job["id"], reg
        take2 = wait_for(client, reg["job_id"])
        assert take2["status"] == "succeeded" and take2["prompt"] == first_job["prompt"], take2


def test_agent_local_planner_modes():
    from app.agent import local_plan
    # image attached + animate -> image_to_video
    plan = local_plan("Animate this image, waves moving", [Path("/tmp/x.png")])
    params = [s["params"] for s in plan["steps"] if s["tool"] == "generate_video"][0]
    assert params["mode"] == "image_to_video"
    # unknown / empty-ish -> still a safe text_to_video plan, valid tools only
    plan = local_plan("hello there friend", [])
    assert all(s["tool"] in {"plan_shots", "build_settings", "generate_video",
                             "generate_image", "generate_series", "check_job", "list_jobs",
                             "list_models", "model_info", "validate_settings",
                         "inspect_media", "regenerate_job"} for s in plan["steps"])
