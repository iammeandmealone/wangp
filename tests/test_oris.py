"""Tests for Oris — our own agent (backend/app/antwan.py) with the real live pipeline.

Oris is built with official Deepy as reference; /api/oris/* and
/api/deepy/* remain working aliases of /api/oris/*.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault("DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test"))

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402


_TINY_MP4: bytes | None = None


def _tiny_mp4() -> bytes:
    """A real 0.5s mp4 generated with ffmpeg (live pipeline needs real media)."""
    global _TINY_MP4
    if _TINY_MP4 is None:
        import subprocess
        import tempfile
        from imageio_ffmpeg import get_ffmpeg_exe
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ref.mp4"
            subprocess.run([get_ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
                            "color=c=red:s=160x90:d=0.5:r=12", "-pix_fmt", "yuv420p", str(p)],
                           check=True, capture_output=True)
            _TINY_MP4 = p.read_bytes()
    return _TINY_MP4


def wait_for(client, job_id, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"succeeded", "failed", "cancelled"}:
            return job
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def new_session(client):
    r = client.post("/api/oris/sessions", json={})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def send(client, sid, message, **kw):
    r = client.post(f"/api/oris/sessions/{sid}/messages", data={"message": message, "context": "{}"}, **kw)
    assert r.status_code == 200, r.text
    return r.json()


def test_tools_and_health():
    from app.oris import AGENT_NAME
    from app.antwan import AGENT_NAME as ORIS_NAME  # former-name shim still works
    from app.agent import AGENT_NAME as SHIM_NAME  # pre-Oris import path still works
    assert AGENT_NAME == ORIS_NAME == SHIM_NAME == "Oris"
    with TestClient(app) as client:
        body = client.get("/api/oris/tools").json()
        names = {t["name"] for t in body["tools"]}
        assert names == {"plan_shots", "build_settings", "generate_video",
                         "generate_image", "generate_series", "check_job", "list_jobs",
                         "list_models", "model_info", "validate_settings",
                         "inspect_media", "regenerate_job", "list_templates",
                         "set_default_template", "clear_default_template",
                         "cancel_job", "delete_job"}
        assert body["agent"]["name"] == "Oris" and "discover" in body["agent"]["workflow"][0]
        # former-name alias routes still respond identically
        assert client.get("/api/antwan/tools").status_code == 200
        assert client.get("/api/agent/tools").status_code == 200
        assert client.get("/api/deepy/tools").status_code == 200
        h = client.get("/api/health").json()
        assert h["app"]["name"] == "Antwan" and h["model"]["name"] == "Oris"  # Antwan = app, Oris = model
        assert h["oris"]["name"] == "Oris" and h["oris"]["planner"] == "local"  # no ORIS_/ANTWAN_LLM key in tests
        assert h["antwan"] == h["oris"] and h["agent"] == h["oris"] and h["deepy"] == h["oris"] and h["model"] == h["oris"]  # compat aliases


def test_oris_migrates_antwan_tables_and_preferences(tmp_path, monkeypatch):
    """A DB created under the former name (antwan_*) keeps its sessions and
    remembered default template after the Oris rename migration."""
    import sqlite3
    import app.config as cfg
    from app import oris

    db_path = tmp_path / "old-wangp.db"
    c = sqlite3.connect(db_path)
    c.executescript("""
        CREATE TABLE antwan_sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE antwan_messages (id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
            role TEXT NOT NULL, content TEXT NOT NULL DEFAULT '',
            steps_json TEXT NOT NULL DEFAULT '[]', attachments_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL);
        CREATE TABLE antwan_preferences (session_id TEXT NOT NULL, key TEXT NOT NULL,
            value TEXT NOT NULL DEFAULT '', PRIMARY KEY (session_id, key));
        INSERT INTO antwan_sessions VALUES ('old-session-1', 'old chat', 't', 't');
        INSERT INTO antwan_preferences VALUES ('old-session-1', 'default_template', 'VACE Edit');
    """)
    c.commit(); c.close()

    monkeypatch.setattr(cfg, "DB_PATH", db_path)
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    session = oris.get_session("old-session-1")  # triggers the migration
    assert session is not None and session["title"] == "old chat"
    assert oris._default_template("old-session-1") == "VACE Edit"
    c = sqlite3.connect(db_path)
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "oris_sessions" in tables and "antwan_preferences" not in tables
    c.close()


def test_oris_llm_consolidated_to_one_default_model():
    """One env set, one chain (gpt-4o -> gpt-4o-mini -> local): a key alone
    selects the defaults, legacy AGENT_/DEEPY_ env names are ignored,
    no key -> local planner."""
    import importlib
    import app.config as cfg
    from app import oris

    keys = ["ORIS_LLM_MODEL", "ORIS_LLM_API_KEY", "ORIS_LLM_BASE_URL", "ORIS_LLM_FALLBACK_MODEL",
            "ANTWAN_LLM_MODEL", "ANTWAN_LLM_API_KEY", "ANTWAN_LLM_BASE_URL", "ANTWAN_LLM_FALLBACK_MODEL", "OPENAI_API_KEY",
            "AGENT_LLM_MODEL", "AGENT_LLM_API_KEY", "DEEPY_LLM_MODEL", "DEEPY_LLM_API_KEY"]
    saved = {k: os.environ.get(k) for k in keys}

    def restore():
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        importlib.reload(cfg)

    try:
        for k in keys:
            os.environ.pop(k, None)
        os.environ["AGENT_LLM_MODEL"] = "legacy-ignored"
        os.environ["DEEPY_LLM_API_KEY"] = "legacy"
        importlib.reload(cfg)
        assert cfg.ORIS_LLM_MODEL == "" and not oris.llm_configured()["configured"]
        assert not hasattr(cfg, "DEEPY_LLM_MODEL")  # consolidated away

        os.environ.pop("AGENT_LLM_MODEL")
        os.environ.pop("DEEPY_LLM_API_KEY")
        os.environ["ORIS_LLM_API_KEY"] = "test-key"
        importlib.reload(cfg)
        assert cfg.ORIS_LLM_MODEL == cfg.ORIS_LLM_MODEL_DEFAULT == "gpt-4o"
        assert cfg.ANTWAN_LLM_MODEL == "gpt-4o"  # former-name alias stays in sync
        assert cfg.ORIS_LLM_FALLBACK_MODEL == cfg.ORIS_LLM_FALLBACK_MODEL_DEFAULT == "gpt-4o-mini"
        conf = oris.llm_configured()
        assert conf["configured"] is True and conf["model"] == "gpt-4o"
        assert conf["fallback_model"] == "gpt-4o-mini"
        assert conf["model_chain"] == ["gpt-4o", "gpt-4o-mini"]

        # former-name ANTWAN_LLM_* env still works as a fallback
        os.environ.pop("ORIS_LLM_API_KEY")
        os.environ["ANTWAN_LLM_API_KEY"] = "test-key"
        importlib.reload(cfg)
        assert cfg.ORIS_LLM_MODEL == "gpt-4o"

        # explicit override remains for self-hosted OpenAI-compatible endpoints
        os.environ["ORIS_LLM_MODEL"] = "llama3.1"
        os.environ["ORIS_LLM_BASE_URL"] = "http://localhost:11434/v1"
        os.environ.pop("ANTWAN_LLM_API_KEY")
        importlib.reload(cfg)
        assert cfg.ORIS_LLM_MODEL == "llama3.1" and cfg.ORIS_LLM_BASE_URL.endswith("11434/v1")
    finally:
        restore()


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
        saved = client.get(f"/api/oris/sessions/{sid}").json()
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
        # with the video attached it queues a recreate job (live mode transforms it)
        out2 = send(client, sid, "Recreate this video as a rainy neon night scene",
                    files=[("files", ("ref.mp4", _tiny_mp4(), "video/mp4"))])
        gen2 = [s for s in out2["steps"] if s["tool"] == "generate_video"][0]
        assert gen2["status"] == "queued", gen2
        job = wait_for(client, gen2["job_id"])
        assert job["mode"] == "video_recreate" and job["status"] == "succeeded", job


def test_agent_series_endpoint_queues_shots_in_order():
    with TestClient(app) as client:
        sid = new_session(client)
        r = client.post(f"/api/oris/sessions/{sid}/series", data={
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
        saved = client.get(f"/api/oris/sessions/{sid}").json()
        assert "series" in saved["messages"][-1]["content"].lower()


def test_agent_series_recreate_needs_video():
    with TestClient(app) as client:
        sid = new_session(client)
        r = client.post(f"/api/oris/sessions/{sid}/series", data={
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
        # backward-compat alias routes (/api/agent/*, /api/deepy/*) still respond
        assert client.get("/api/oris/tools").status_code == 200
        assert client.get("/api/agent/tools").status_code == 200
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
                   files=[("files", ("ref.mp4", _tiny_mp4(), "video/mp4"))])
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
                   files=[("files", ("ref.mp4", _tiny_mp4(), "video/mp4"))])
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


def test_antwan_lists_templates_and_remembers_default_template():
    with TestClient(app) as client:
        sid = new_session(client)
        # list the named templates (Deepy-style per-tool templates)
        out = send(client, sid, "What templates do you have?")
        step = [s for s in out["steps"] if s["tool"] == "list_templates"][0]
        assert step["status"] == "done" and "VACE Edit" in step["summary"], step
        assert {t["name"] for t in step["templates"]} >= {"Video Generator", "VACE Edit", "Image Generator"}
        assert step["default_template"] == ""  # nothing remembered yet in this chat

        # remember a default template for this chat (configured template)
        out2 = send(client, sid, "Always use VACE Edit for recreates")
        setstep = [s for s in out2["steps"] if s["tool"] == "set_default_template"][0]
        assert setstep["status"] == "done" and setstep["template"] == "VACE Edit", setstep

        # ...which now steers a recreate that doesn't name a model
        out3 = send(client, sid, "Recreate this video as a rainy neon night scene",
                    files=[("files", ("ref.mp4", _tiny_mp4(), "video/mp4"))])
        gen = [s for s in out3["steps"] if s["tool"] == "generate_video"][0]
        assert "VACE Edit" in gen["summary"] and gen["preflight"]["template"] == "VACE Edit", gen
        job = wait_for(client, gen["job_id"])
        assert job["model_type"] == "vace_14B", job

        # forgetting the default returns to the mode's standard template
        out4 = send(client, sid, "Forget my default template")
        assert [s for s in out4["steps"] if s["tool"] == "clear_default_template"][0]["status"] == "done"
        out5 = send(client, sid, "Recreate this video as a rainy neon night scene",
                    files=[("files", ("ref.mp4", _tiny_mp4(), "video/mp4"))])
        gen5 = [s for s in out5["steps"] if s["tool"] == "generate_video"][0]
        assert "VACE Edit" not in gen5["summary"], gen5
        assert wait_for(client, gen5["job_id"])["model_type"] == "bernini"


def _make_direct_video(client, prompt="a cat on the moon"):
    r = client.post("/api/jobs", data={"prompt": prompt, "mode": "text_to_video", "video_length": 25})
    assert r.status_code == 201, r.text
    job = wait_for(client, r.json()["id"])
    assert job["status"] == "succeeded" and job["output_names"], job
    return job


def test_antwan_recreates_previous_video_without_attachment():
    with TestClient(app) as client:
        _make_direct_video(client)
        sid = new_session(client)
        # Deepy-style media reference: no upload needed, Oris resolves
        # "the previous video" to the latest finished job's output.
        out = send(client, sid, "Recreate the previous video as a rainy neon night scene")
        assert "previous video" in out["assistant_message"]["content"].lower(), out["assistant_message"]
        gen = [s for s in out["steps"] if s["tool"] == "generate_video"][0]
        assert gen["status"] == "queued", gen
        job = wait_for(client, gen["job_id"])
        assert job["mode"] == "video_recreate" and job["status"] == "succeeded", job


def test_antwan_uses_frame_from_previous_video_and_animates():
    with TestClient(app) as client:
        _make_direct_video(client, "waves at sunrise")
        sid = new_session(client)
        out = send(client, sid, "Take the frame at 0 seconds from the previous video and animate it with moving waves")
        assert "frame at 0s" in out["assistant_message"]["content"].lower(), out["assistant_message"]
        gen = [s for s in out["steps"] if s["tool"] == "generate_video"][0]
        assert gen["status"] == "queued", gen
        job = wait_for(client, gen["job_id"])
        assert job["mode"] == "image_to_video" and job["status"] == "succeeded", job


def test_agent_local_planner_modes():
    from app.oris import local_plan
    # image attached + animate -> image_to_video
    plan = local_plan("Animate this image, waves moving", [Path("/tmp/x.png")])
    params = [s["params"] for s in plan["steps"] if s["tool"] == "generate_video"][0]
    assert params["mode"] == "image_to_video"
    # unknown / empty-ish -> still a safe text_to_video plan, valid tools only
    plan = local_plan("hello there friend", [])
    assert all(s["tool"] in {"plan_shots", "build_settings", "generate_video",
                             "generate_image", "generate_series", "check_job", "list_jobs",
                             "list_models", "model_info", "validate_settings",
                             "inspect_media", "regenerate_job", "list_templates",
                             "set_default_template", "clear_default_template"}
           for s in plan["steps"])
