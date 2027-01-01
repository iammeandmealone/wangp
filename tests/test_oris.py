"""Tests for Oris — our own agent (backend/app/oris.py) with the real live pipeline.

/api/oris/* is the canonical route set; /api/antwan/* and /api/agent/*
remain working aliases.
"""

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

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
            subprocess.run(
                [
                    get_ffmpeg_exe(),
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=red:s=160x90:d=0.5:r=12",
                    "-pix_fmt",
                    "yuv420p",
                    str(p),
                ],
                check=True,
                capture_output=True,
            )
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


# Uploads are content-checked now (app/media_check.py): these tests are about
# caps and plumbing, so give them bytes that really are the container they claim.
PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 32
MP3_BYTES = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 32


def new_session(client):
    r = client.post("/api/oris/sessions", json={})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def send(client, sid, message, **kw):
    r = client.post(
        f"/api/oris/sessions/{sid}/messages",
        data={"message": message, "context": "{}"},
        **kw,
    )
    assert r.status_code == 200, r.text
    return r.json()


class _ScriptedChat:
    """Stand-in for llm.chat in the chat-integration tests below: plays
    queued agent-loop turns (tool decision, then final) in order across
    sends. Oris is model-only now, so these tests script the model the way
    tests/test_oris_agent_loop.py does — everything downstream of the
    script (tool execution, preflight, pipeline, persistence) is real."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.calls = []

    def __call__(self, messages, temperature=0.3):
        self.calls.append(messages)
        content = self.turns.pop(0)  # IndexError if over-called: loud failure
        return {"choices": [{"message": {"content": content}}]}, "scripted-model"

    def add(self, *turns):
        self.turns.extend(turns)


def _script_model(monkeypatch, *turns):
    from app import oris as _oris

    fake = _ScriptedChat(*turns)
    monkeypatch.setattr(_oris.config, "ORIS_LLM_MODEL", "scripted-model")
    monkeypatch.setattr(_oris.llm, "chat", fake)
    return fake


def _tool_turn(name, **params):
    return json.dumps({"thought": "t", "tool": name, "params": params})


def _final_turn(text):
    return json.dumps({"thought": "t", "final": text})


def test_tools_and_health():
    from app.oris import AGENT_NAME
    from app.antwan import AGENT_NAME as ORIS_NAME  # former-name shim still works
    from app.agent import AGENT_NAME as SHIM_NAME  # pre-Oris import path still works

    assert AGENT_NAME == ORIS_NAME == SHIM_NAME == "Oris"
    with TestClient(app) as client:
        body = client.get("/api/oris/tools").json()
        names = {t["name"] for t in body["tools"]}
        assert names == {
            "plan_shots",
            "build_settings",
            "generate_video",
            "generate_series",
            "check_job",
            "list_jobs",
            "list_models",
            "model_info",
            "validate_settings",
            "inspect_media",
            "regenerate_job",
            "list_templates",
            "list_presets",
            "wait_for_job",
            "chain_jobs",
            "set_default_template",
            "clear_default_template",
            "cancel_job",
            "delete_job",
            "remember_memory",
            "recall_memory",
            "forget_memory",
        }
        assert (
            body["agent"]["name"] == "Oris"
            and "discover" in body["agent"]["workflow"][0]
        )
        # former-name alias routes still respond identically
        assert client.get("/api/antwan/tools").status_code == 200
        assert client.get("/api/agent/tools").status_code == 200
        h = client.get("/api/health").json()
        assert (
            h["app"]["name"] == "Antwan" and h["model"]["name"] == "Oris"
        )  # Antwan = app, Oris = model
        assert (
            h["oris"]["name"] == "Oris" and h["oris"]["planner"] == "model-unconfigured"
        )  # no ORIS_/ANTWAN_LLM key in tests
        assert (
            h["antwan"] == h["oris"]
            and h["agent"] == h["oris"]
            and h["model"] == h["oris"]
        )  # compat aliases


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
    c.commit()
    c.close()

    monkeypatch.setattr(cfg, "DB_PATH", db_path)
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    session = oris.get_session("old-session-1")  # triggers the migration
    assert session is not None and session["title"] == "old chat"
    assert oris._default_template("old-session-1") == "VACE Edit"
    c = sqlite3.connect(db_path)
    tables = {
        r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "oris_sessions" in tables and "antwan_preferences" not in tables
    c.close()


def test_oris_llm_consolidated_to_one_default_model():
    """One env set, one chain (gpt-4o -> gpt-4o-mini): a key alone
    selects the defaults, legacy AGENT_ env names are ignored,
    no key -> no model configured (Oris replies with setup help)."""
    import importlib
    import app.config as cfg
    from app import oris

    keys = [
        "ORIS_LLM_MODEL",
        "ORIS_LLM_API_KEY",
        "ORIS_LLM_BASE_URL",
        "ORIS_LLM_FALLBACK_MODEL",
        "ANTWAN_LLM_MODEL",
        "ANTWAN_LLM_API_KEY",
        "ANTWAN_LLM_BASE_URL",
        "ANTWAN_LLM_FALLBACK_MODEL",
        "OPENAI_API_KEY",
        "AGENT_LLM_MODEL",
        "AGENT_LLM_API_KEY",
    ]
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
        importlib.reload(cfg)
        assert cfg.ORIS_LLM_MODEL == "" and not oris.llm_configured()["configured"]

        os.environ.pop("AGENT_LLM_MODEL")
        os.environ["ORIS_LLM_API_KEY"] = "test-key"
        importlib.reload(cfg)
        assert cfg.ORIS_LLM_MODEL == cfg.ORIS_LLM_MODEL_DEFAULT == "gpt-4o"
        assert cfg.ANTWAN_LLM_MODEL == "gpt-4o"  # former-name alias stays in sync
        assert (
            cfg.ORIS_LLM_FALLBACK_MODEL
            == cfg.ORIS_LLM_FALLBACK_MODEL_DEFAULT
            == "gpt-4o-mini"
        )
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
        assert cfg.ORIS_LLM_MODEL == "llama3.1" and cfg.ORIS_LLM_BASE_URL.endswith(
            "11434/v1"
        )
    finally:
        restore()


def test_agent_makes_a_video_job(monkeypatch):
    with TestClient(app) as client:
        sid = new_session(client)
        fake = _script_model(
            monkeypatch,
            _tool_turn(
                "generate_video",
                prompt="a cat walking on the moon",
                mode="text_to_video",
                resolution="832x480",
                video_length=121,
            ),
            _final_turn("Making your video now."),
        )
        out = send(client, sid, "Make a video of a cat walking on the moon, 5 seconds")
        steps = out["steps"]
        gen = [s for s in steps if s["tool"] == "generate_video"]
        assert gen and gen[0]["status"] == "queued" and gen[0]["job_id"], steps
        job = wait_for(client, gen[0]["job_id"])
        assert job["status"] == "succeeded", job
        assert job["mode"] == "text_to_video"
        assert (
            job["video_length"] == 121
        )  # 5s * 24fps + 1, supplied by the (scripted) model
        # session persisted both messages
        saved = client.get(f"/api/oris/sessions/{sid}").json()
        assert [m["role"] for m in saved["messages"]] == ["user", "assistant"]
        # follow-up in the same session: check that job
        fake.add(
            _tool_turn("check_job", job_id=job["id"]),
            _final_turn("That job is done."),
        )
        out2 = send(client, sid, f"Check job {job['id']} status")
        chk = [s for s in out2["steps"] if s["tool"] == "check_job"][0]
        assert "succeeded" in chk["summary"], chk


def test_agent_plans_shots_without_generating(monkeypatch):
    with TestClient(app) as client:
        sid = new_session(client)
        _script_model(
            monkeypatch,
            _tool_turn("plan_shots", topic="an ad about a coffee brand", shot_count=3),
            _final_turn("Here's your 3-shot storyboard."),
        )
        before = len(client.get("/api/jobs").json()["jobs"])
        out = send(
            client, sid, "Plan a 3-shot storyboard for an ad about a coffee brand"
        )
        plan = [s for s in out["steps"] if s["tool"] == "plan_shots"][0]
        assert plan["status"] == "done" and len(plan["shots"]) == 3, plan
        assert len(client.get("/api/jobs").json()["jobs"]) == before  # nothing queued


def test_agent_recreate_needs_attached_video(monkeypatch):
    with TestClient(app) as client:
        sid = new_session(client)
        # needs_input short-circuits the loop, so send 1 consumes one turn
        _script_model(
            monkeypatch,
            _tool_turn(
                "generate_video",
                mode="video_recreate",
                prompt="a rainy neon night scene",
            ),
            _tool_turn(
                "generate_video",
                mode="video_recreate",
                prompt="a rainy neon night scene",
            ),
            _final_turn("Recreating it as a rainy neon night."),
        )
        out = send(client, sid, "Recreate this video as a rainy neon night scene")
        gen = [s for s in out["steps"] if s["tool"] == "generate_video"]
        assert gen and gen[0]["status"] == "needs_input", out["steps"]
        # with the video attached it queues a recreate job (live mode transforms it)
        out2 = send(
            client,
            sid,
            "Recreate this video as a rainy neon night scene",
            files=[("files", ("ref.mp4", _tiny_mp4(), "video/mp4"))],
        )
        gen2 = [s for s in out2["steps"] if s["tool"] == "generate_video"][0]
        assert gen2["status"] == "queued", gen2
        job = wait_for(client, gen2["job_id"])
        assert job["mode"] == "video_recreate" and job["status"] == "succeeded", job


def test_agent_series_endpoint_queues_shots_in_order():
    with TestClient(app) as client:
        sid = new_session(client)
        r = client.post(
            f"/api/oris/sessions/{sid}/series",
            data={
                "topic": "a robot learning to surf",
                "shot_count": 3,
                "mode": "text_to_video",
                "style_prompt": "same robot, same cinematic style",
            },
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["series_id"] and len(body["shots"]) == 3, body
        jobs = []
        for shot in body["shots"]:
            job = wait_for(client, shot["job_id"])
            assert job["status"] == "succeeded", job
            jobs.append(job)
        assert {j["series_id"] for j in jobs} == {body["series_id"]}
        assert [
            j["shot_index"] for j in sorted(jobs, key=lambda j: j["shot_index"])
        ] == [0, 1, 2]
        assert all(j["shot_count"] == 3 and "robot" in j["series_title"] for j in jobs)
        # series was recorded in the chat session
        saved = client.get(f"/api/oris/sessions/{sid}").json()
        assert "series" in saved["messages"][-1]["content"].lower()


def test_agent_series_recreate_needs_video():
    with TestClient(app) as client:
        sid = new_session(client)
        r = client.post(
            f"/api/oris/sessions/{sid}/series",
            data={"topic": "neon remake", "shot_count": 2, "mode": "video_recreate"},
        )
        assert r.status_code == 422, r.text  # no reference video attached


def test_agent_chat_series_request(monkeypatch):
    with TestClient(app) as client:
        sid = new_session(client)
        _script_model(
            monkeypatch,
            _tool_turn(
                "generate_series", topic="a robot learning to surf", shot_count=3
            ),
            _final_turn("Series queued — 3 shots in order."),
        )
        out = send(
            client, sid, "Make a series of 3 videos about a robot learning to surf"
        )
        series = [s for s in out["steps"] if s["tool"] == "generate_series"]
        assert (
            series
            and series[0]["status"] == "queued"
            and len(series[0].get("job_ids", [])) == 3
        ), out["steps"]
        for jid in series[0]["job_ids"]:
            assert wait_for(client, jid)["series_id"] == series[0]["series_id"]


def test_agent_discovers_models_and_alias_paths_still_work(monkeypatch):
    with TestClient(app) as client:
        # backward-compat alias routes (/api/agent/*) still respond
        assert client.get("/api/oris/tools").status_code == 200
        assert client.get("/api/agent/tools").status_code == 200
        sid = new_session(client)
        fake = _script_model(
            monkeypatch,
            _tool_turn("list_models", mode="video_recreate"),
            _final_turn("Here are the recreate-capable models."),
        )
        out = send(client, sid, "Which models can recreate a video?")
        step = [s for s in out["steps"] if s["tool"] == "list_models"][0]
        ids = {m["model_type"] for m in step["models"]}
        assert {"bernini", "vace_14B", "minimax_h3_control_pruned"} <= ids, ids
        fake.add(
            _tool_turn("model_info", model_type="vace_14B"),
            _final_turn("VACE is a recreate specialist."),
        )
        out2 = send(client, sid, "Tell me about the VACE model")
        info = [s for s in out2["steps"] if s["tool"] == "model_info"][0]
        assert info["status"] == "done" and info["model_type"] == "vace_14B", info


def test_agent_spoken_model_name_steers_generation(monkeypatch):
    with TestClient(app) as client:
        sid = new_session(client)
        _script_model(
            monkeypatch,
            _tool_turn(
                "generate_video",
                mode="video_recreate",
                model_type="vace_14B",
                prompt="a rainy neon night",
            ),
            _final_turn("Recreating with VACE."),
            # Bernini recreate without an attachment -> needs_input (1 turn)
            _tool_turn(
                "generate_video",
                mode="video_recreate",
                model_type="bernini",
                prompt="cinematic",
            ),
        )
        out = send(
            client,
            sid,
            "Use VACE to recreate this as a rainy neon night",
            files=[("files", ("ref.mp4", _tiny_mp4(), "video/mp4"))],
        )
        gen = [s for s in out["steps"] if s["tool"] == "generate_video"][0]
        assert gen["status"] == "queued", gen
        job = wait_for(client, gen["job_id"])
        assert job["model_type"] == "vace_14B" and job["mode"] == "video_recreate", job
        # bare model name also steers mode: "use Bernini" -> recreate (needs video)
        out2 = send(client, sid, "Use Bernini to make it cinematic")
        gen2 = [s for s in out2["steps"] if s["tool"] == "generate_video"][0]
        assert gen2["status"] == "needs_input", gen2


def test_agent_templates_preflight_inspect_and_regenerate(monkeypatch):
    with TestClient(app) as client:
        sid = new_session(client)
        _script_model(
            monkeypatch,
            _tool_turn(
                "generate_video",
                mode="video_recreate",
                template="VACE Edit",
                prompt="a rainy neon night",
            ),
            _final_turn("Recreating with the VACE Edit template."),
            _tool_turn(
                "validate_settings", mode="video_recreate", template="VACE Edit"
            ),
            _final_turn("That config needs a reference video."),
            _tool_turn("inspect_media"),
            _final_turn("Here's how the result looks."),
            _tool_turn("regenerate_job"),
            _final_turn("New take queued."),
        )
        # template + auto-preflight ride along on generation steps
        out = send(
            client,
            sid,
            "Use VACE to recreate this as a rainy neon night",
            files=[("files", ("ref.mp4", _tiny_mp4(), "video/mp4"))],
        )
        gen = [s for s in out["steps"] if s["tool"] == "generate_video"][0]
        assert "VACE Edit" in gen["summary"], gen
        assert (
            gen["preflight"]["ok"] is True
            and gen["preflight"]["template"] == "VACE Edit"
        ), gen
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
        assert (
            ins["status"] == "done" and first_job["output_names"][0] in ins["summary"]
        ), ins

        # regenerate = a new take with a fresh seed, same job otherwise
        out_r = send(client, sid, "Regenerate the latest job with a new seed")
        reg = [s for s in out_r["steps"] if s["tool"] == "regenerate_job"][0]
        assert reg["status"] == "queued" and reg["job_id"] != first_job["id"], reg
        take2 = wait_for(client, reg["job_id"])
        assert (
            take2["status"] == "succeeded" and take2["prompt"] == first_job["prompt"]
        ), take2


def test_antwan_lists_templates_and_remembers_default_template(monkeypatch):
    with TestClient(app) as client:
        sid = new_session(client)
        _script_model(
            monkeypatch,
            _tool_turn("list_templates"),
            _final_turn("Here are the templates."),
            _tool_turn("set_default_template", template="VACE Edit"),
            _final_turn("VACE Edit is now this chat's default for recreates."),
            _tool_turn(
                "generate_video",
                mode="video_recreate",
                prompt="a rainy neon night scene",
            ),
            _final_turn("Recreating with your default template."),
            _tool_turn("clear_default_template"),
            _final_turn("Default template forgotten."),
            _tool_turn(
                "generate_video",
                mode="video_recreate",
                prompt="a rainy neon night scene",
            ),
            _final_turn("Recreating with the standard template."),
        )
        # list the named templates (per-tool templates)
        out = send(client, sid, "What templates do you have?")
        step = [s for s in out["steps"] if s["tool"] == "list_templates"][0]
        assert step["status"] == "done" and "VACE Edit" in step["summary"], step
        assert {t["name"] for t in step["templates"]} >= {
            "Video Generator",
            "VACE Edit",
        }
        assert step["default_template"] == ""  # nothing remembered yet in this chat

        # remember a default template for this chat (configured template)
        out2 = send(client, sid, "Always use VACE Edit for recreates")
        setstep = [s for s in out2["steps"] if s["tool"] == "set_default_template"][0]
        assert (
            setstep["status"] == "done" and setstep["template"] == "VACE Edit"
        ), setstep

        # ...which now steers a recreate that doesn't name a model
        out3 = send(
            client,
            sid,
            "Recreate this video as a rainy neon night scene",
            files=[("files", ("ref.mp4", _tiny_mp4(), "video/mp4"))],
        )
        gen = [s for s in out3["steps"] if s["tool"] == "generate_video"][0]
        assert (
            "VACE Edit" in gen["summary"]
            and gen["preflight"]["template"] == "VACE Edit"
        ), gen
        job = wait_for(client, gen["job_id"])
        assert job["model_type"] == "vace_14B", job

        # forgetting the default returns to the mode's standard template
        out4 = send(client, sid, "Forget my default template")
        assert [s for s in out4["steps"] if s["tool"] == "clear_default_template"][0][
            "status"
        ] == "done"
        out5 = send(
            client,
            sid,
            "Recreate this video as a rainy neon night scene",
            files=[("files", ("ref.mp4", _tiny_mp4(), "video/mp4"))],
        )
        gen5 = [s for s in out5["steps"] if s["tool"] == "generate_video"][0]
        assert "VACE Edit" not in gen5["summary"], gen5
        assert wait_for(client, gen5["job_id"])["model_type"] == "bernini"


def _make_direct_video(client, prompt="a cat on the moon"):
    r = client.post(
        "/api/jobs",
        data={"prompt": prompt, "mode": "text_to_video", "video_length": 25},
    )
    assert r.status_code == 201, r.text
    job = wait_for(client, r.json()["id"])
    assert job["status"] == "succeeded" and job["output_names"], job
    return job


def test_antwan_recreates_previous_video_without_attachment(monkeypatch):
    with TestClient(app) as client:
        _make_direct_video(client)
        sid = new_session(client)
        _script_model(
            monkeypatch,
            _tool_turn(
                "generate_video",
                mode="video_recreate",
                prompt="a rainy neon night scene",
            ),
            _final_turn("Recreating the previous video now."),
        )
        # Media reference: no upload needed, Oris resolves
        # "the previous video" to the latest finished job's output.
        out = send(
            client, sid, "Recreate the previous video as a rainy neon night scene"
        )
        assert "previous video" in out["assistant_message"]["content"].lower(), out[
            "assistant_message"
        ]
        gen = [s for s in out["steps"] if s["tool"] == "generate_video"][0]
        assert gen["status"] == "queued", gen
        job = wait_for(client, gen["job_id"])
        assert job["mode"] == "video_recreate" and job["status"] == "succeeded", job


def test_antwan_uses_frame_from_previous_video_and_animates(monkeypatch):
    with TestClient(app) as client:
        _make_direct_video(client, "waves at sunrise")
        sid = new_session(client)
        _script_model(
            monkeypatch,
            _tool_turn("generate_video", mode="image_to_video", prompt="moving waves"),
            _final_turn("Animating that frame now."),
        )
        out = send(
            client,
            sid,
            "Take the frame at 0 seconds from the previous video and animate it with moving waves",
        )
        assert "frame at 0s" in out["assistant_message"]["content"].lower(), out[
            "assistant_message"
        ]
        gen = [s for s in out["steps"] if s["tool"] == "generate_video"][0]
        assert gen["status"] == "queued", gen
        job = wait_for(client, gen["job_id"])
        assert job["mode"] == "image_to_video" and job["status"] == "succeeded", job


def test_oris_memory_across_sessions_and_forgetting(monkeypatch):
    """Studio-wide memory: remember in one chat, recall/forget in another."""
    import uuid

    tag = "zz" + uuid.uuid4().hex[:8]
    text = f"I prefer vertical reels {tag}"
    with TestClient(app) as client:
        s1 = new_session(client)
        _script_model(
            monkeypatch,
            _tool_turn("remember_memory", text=text, kind="preference"),
            _final_turn("Remembered."),
            _tool_turn("recall_memory"),
            _final_turn("Here's what I remember."),
            _tool_turn("forget_memory", text=tag),
            _final_turn("Forgotten."),
            _tool_turn("forget_memory", text=tag),
            _final_turn("That one was already gone."),
        )
        out = send(client, s1, f"Remember that I prefer vertical reels {tag}")
        step = [s for s in out["steps"] if s["tool"] == "remember_memory"][0]
        assert step["status"] == "done" and step["memory"]["kind"] == "preference", step
        assert tag in step["summary"]

        # a different chat sees it (all chats, unlike the per-chat template)
        s2 = new_session(client)
        out2 = send(client, s2, "What do you remember?")
        step2 = [s for s in out2["steps"] if s["tool"] == "recall_memory"][0]
        assert step2["status"] == "done" and tag in step2["summary"], step2
        assert any(m["text"] == text for m in step2["memories"])

        # the store agrees (memory is chat-flow only; no REST surface)
        from app import oris

        listed = oris.list_memories(tag)
        assert len(listed) == 1 and listed[0]["id"] == step["memory_id"], listed
        assert (
            client.get("/api/oris/memories", params={"query": tag}).status_code == 404
        )

        # forgetting from the other chat removes it everywhere
        out3 = send(client, s2, f"Forget the {tag} thing")
        step3 = [s for s in out3["steps"] if s["tool"] == "forget_memory"][0]
        assert step3["status"] == "done" and tag in step3["summary"], step3
        assert oris.list_memories(tag) == []
        # forgetting again is a clean error, not a crash
        out4 = send(client, s2, f"Forget the {tag} thing")
        assert [s for s in out4["steps"] if s["tool"] == "forget_memory"][0][
            "status"
        ] == "error"


def test_oris_memory_store_and_forget():
    """Store-level: dedup on repeat, kind sanitisation, id-prefix forget.
    Memory is chat-flow only: the old REST endpoints are gone (404)."""
    import uuid
    from app import oris

    tag = "zz" + uuid.uuid4().hex[:8]
    rec1 = oris.remember_fact(f"Project codename {tag} ships Friday", "bogus-kind")
    rec2 = oris.remember_fact(f"  project codename {tag} ships friday  ", "fact")
    assert rec1["created"] and not rec2["created"] and rec1["id"] == rec2["id"]
    assert rec1["kind"] == "note"  # unknown kinds degrade to note
    assert tag in oris._memory_context()  # baked into planner prompts
    # forget by id prefix (the chat forget_memory path), then it's gone
    gone = oris.forget_fact(memory_id=rec1["id"][:8])
    assert gone and gone["id"] == rec1["id"]
    assert oris.forget_fact(memory_id=rec1["id"]) is None  # second forget: clean miss
    assert oris.list_memories(tag) == []
    with TestClient(app) as client:
        assert (
            client.get("/api/oris/memories", params={"query": tag}).status_code == 404
        )
        # DELETE hits the SPA catch-all mount (405), GET a real 404: routes gone
        assert client.delete(f"/api/oris/memories/{rec1['id']}").status_code in (
            404,
            405,
        )


def test_oris_memory_planner_edges(monkeypatch):
    """Empty remember is an error step; 'forget my default template' still
    routes to the per-chat template tools, not studio memory."""
    from app import oris

    res = oris.execute_steps(
        "edge-session", [{"tool": "remember_memory", "params": {}}], []
    )
    assert res[0]["status"] == "error"
    # (routing is the model's job now: its clear_default_template choice
    # passes the wrapper untouched, ahead of any memory interpretation)
    _script_model(
        monkeypatch,
        json.dumps(
            {
                "reply": "ok",
                "steps": [{"tool": "clear_default_template", "params": {}}],
            }
        ),
    )
    # _ScriptedChat plays loop turns; plan() sees the same JSON shape, so
    # drive it through the single-shot wrapper with a plan-shaped turn.
    plan, _label = oris.MODEL.plan("Forget my default template", [])
    assert [s["tool"] for s in plan["steps"]] == ["clear_default_template"]
    # memory tools are registered and profiled
    assert {"remember_memory", "recall_memory", "forget_memory"} <= oris.TOOL_NAMES
    assert "remember_memory" in oris.AGENT_PROFILES["general"]["tools"]
    assert "remember_memory" in oris.MUTATING_TOOLS
    assert "recall_memory" not in oris.MUTATING_TOOLS


def test_oris_memory_is_chat_flow_only():
    """Memory is baked into chat/planner context, never shown as a surface:
    no panel component, no panel wiring in the Oris view, no memories REST
    calls in the client, no OrisMemory type."""
    root = Path(__file__).resolve().parents[1]
    api_ts = (root / "frontend/src/api.ts").read_text(encoding="utf-8")
    oris_view = (root / "frontend/src/components/OrisView.tsx").read_text(
        encoding="utf-8"
    )
    types_ts = (root / "frontend/src/types.ts").read_text(encoding="utf-8")
    assert not (root / "frontend/src/components/MemoriesPanel.tsx").exists()
    assert "MemoriesPanel" not in oris_view
    assert "/api/oris/memories" not in api_ts and "deleteMemory" not in api_ts
    assert "interface OrisMemory" not in types_ts


def _isolated_oris(tmp_path, monkeypatch):
    """Point the Oris store at a throwaway DB under tmp_path (same pattern
    as the migration test) and return the oris module."""
    import app.config as cfg
    from app import oris

    monkeypatch.setattr(cfg, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    return oris


def test_get_session_tolerates_corrupt_stored_json(tmp_path, monkeypatch):
    """A chat with corrupt/legacy-shaped steps_json must still load (the
    broken row degrades to empty steps/attachments, not a 500 forever)."""
    import sqlite3

    oris = _isolated_oris(tmp_path, monkeypatch)
    s = oris.create_session("chat")
    oris._add_message(s["id"], "assistant", "hi", steps=[{"tool": "x"}], attachments=[])

    c = sqlite3.connect(tmp_path / "test.db")
    c.execute(
        "UPDATE oris_messages SET steps_json='{broken', attachments_json='{\"a\": 1}'"
    )
    c.commit()
    c.close()
    msg = oris.get_session(s["id"])["messages"][-1]
    assert msg["steps"] == [] and msg["attachments"] == []

    c = sqlite3.connect(tmp_path / "test.db")
    c.execute("UPDATE oris_messages SET steps_json='5', attachments_json='[7, null]'")
    c.commit()
    c.close()
    msg = oris.get_session(s["id"])["messages"][-1]
    assert msg["steps"] == []
    assert msg["attachments"] == ["7"]  # null entries dropped, rest str()-coerced


def test_list_sessions_limit_is_clamped(tmp_path, monkeypatch):
    oris = _isolated_oris(tmp_path, monkeypatch)
    for i in range(3):
        oris.create_session(f"c{i}")
    assert len(oris.list_sessions(-1)) == 1  # SQLite LIMIT -1 would mean unlimited
    assert len(oris.list_sessions(10**9)) == 3
    assert len(oris.list_sessions("bogus")) == 3  # falls back to the default
    assert len(oris.list_sessions(2)) == 2


def test_llm_planners_bound_history_and_message(tmp_path, monkeypatch):
    """Both LLM paths (single-shot plan + agent loop) send a bounded,
    well-shaped history: huge stored messages can't blow up the request,
    garbage entries are dropped, roles are validated."""
    import json as _json

    oris = _isolated_oris(tmp_path, monkeypatch)
    monkeypatch.setattr(oris.config, "ORIS_LLM_MODEL", "fake-model")
    captured = []

    def fake_plan_chat(convo, temperature=0.3):
        captured.append([dict(m) for m in convo])
        return (
            {
                "choices": [
                    {"message": {"content": _json.dumps({"reply": "ok", "steps": []})}}
                ]
            },
            "fake",
        )

    monkeypatch.setattr(oris.llm, "chat", fake_plan_chat)

    history = [
        {"role": "user", "content": "u" * 5000},
        {"role": "assistant", "content": "a" * 5000},
        "garbage",
        {"role": "system", "content": "s" * 100},
    ] + [
        {"role": "user", "content": ("t" * 5000 if i == 3 else f"turn {i}")}
        for i in range(4)
    ]
    planned, label = oris.MODEL.plan("m" * 10000, [], history, {})
    assert label == "llm:fake"
    convo = captured[-1]
    assert convo[0]["role"] == "system"
    assert convo[-1] == {"role": "user", "content": "m" * 6000}
    hist_msgs = convo[1:-1]
    assert len(hist_msgs) == 5  # last 6 entries, the non-dict one dropped
    assert all(len(m["content"]) <= 1500 for m in hist_msgs)
    assert max(len(m["content"]) for m in hist_msgs) == 1500
    assert all(m["role"] in ("user", "assistant") for m in hist_msgs)

    def fake_final_chat(convo, temperature=0.3):
        captured.append([dict(m) for m in convo])
        return (
            {
                "choices": [
                    {
                        "message": {
                            "content": _json.dumps({"thought": "hi", "final": "done"})
                        }
                    }
                ]
            },
            "fake",
        )

    monkeypatch.setattr(oris.llm, "chat", fake_final_chat)
    out = oris.run_agent_loop("sid", "n" * 9000, [], history, {})
    assert out is not None and out[0] == "done"
    convo = captured[-1]
    assert convo[-1] == {"role": "user", "content": "n" * 6000}
    assert all(len(m["content"]) <= 1500 for m in convo[1:-1])
    assert all(m["role"] in ("user", "assistant") for m in convo[1:-1])


def test_execute_steps_tolerates_malformed_steps(tmp_path, monkeypatch):
    """Malformed step entries / non-dict params become contained error
    results — one bad step never kills the whole execution."""
    oris = _isolated_oris(tmp_path, monkeypatch)
    results = oris.execute_steps(
        "sid",
        [None, "junk", {"tool": "list_jobs", "params": "not-a-dict"}, {"nope": 1}],
        [],
        {},
    )
    assert len(results) == 4
    assert results[0]["status"] == "error" and "Malformed" in results[0]["summary"]
    assert results[1]["status"] == "error" and "Malformed" in results[1]["summary"]
    assert results[2]["tool"] == "list_jobs" and results[2]["status"] == "done"
    assert results[3]["status"] == "error" and "Unknown tool" in results[3]["summary"]


def test_handle_message_and_create_session_coerce_inputs(tmp_path, monkeypatch):
    oris = _isolated_oris(tmp_path, monkeypatch)
    s = oris.create_session(12345)  # non-str title used to crash on [:80]
    assert s["title"] == "12345"
    assert oris.create_session("x" * 500)["title"] == "x" * 80

    out = oris.handle_message(s["id"], None, attachments=[str(tmp_path / "clip.mp4")])
    assert (
        out["planner"] == "model-unconfigured"
    )  # no model in tests: setup help, no rules
    assert out["assistant_message"]["role"] == "assistant"
    assert isinstance(out["assistant_message"]["content"], str)
    assert out["user_message"]["content"] == ""


def test_agent_upload_count_cap_rejects_before_saving(tmp_path, monkeypatch):
    """More than MAX_AGENT_UPLOAD_FILES attachments in one message is a
    422 before anything touches disk."""
    import app.config as cfg

    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    with TestClient(app) as client:
        sid = new_session(client)
        files = [
            ("files", (f"f{i}.png", b"x", "image/png"))
            for i in range(cfg.MAX_AGENT_UPLOAD_FILES + 1)
        ]
        r = client.post(
            f"/api/oris/sessions/{sid}/messages",
            data={"message": "hi", "context": "{}"},
            files=files,
        )
        assert r.status_code == 422, r.text
        assert "too many files" in r.json()["detail"]
    upload_dir = tmp_path / "oris_uploads" / sid
    assert not upload_dir.exists() or not any(upload_dir.iterdir())


def test_agent_upload_total_cap_cleans_up_partial_saves(tmp_path, monkeypatch):
    """Two files each under the per-file cap but over the per-message
    total -> 413, and the first (already saved) file is removed too."""
    import app.config as cfg

    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cfg, "MAX_UPLOAD_MB", 1)
    with TestClient(app) as client:
        sid = new_session(client)
        blob = b"x" * 600_000  # 0.6 MB: under 1 MB alone, over it together
        files = [
            ("files", ("a.png", PNG_BYTES + blob, "image/png")),
            ("files", ("b.png", PNG_BYTES + blob, "image/png")),
        ]
        r = client.post(
            f"/api/oris/sessions/{sid}/messages",
            data={"message": "hi", "context": "{}"},
            files=files,
        )
        assert r.status_code == 413, r.text
    upload_dir = tmp_path / "oris_uploads" / sid
    assert not upload_dir.exists() or not any(upload_dir.iterdir())


def test_agent_upload_single_small_file_still_works(tmp_path, monkeypatch):
    import app.config as cfg

    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    with TestClient(app) as client:
        sid = new_session(client)
        r = client.post(
            f"/api/oris/sessions/{sid}/messages",
            data={"message": "what can you do?", "context": "{}"},
            files=[("files", ("pic.png", PNG_BYTES, "image/png"))],
        )
        assert r.status_code == 200, r.text
    saved = list((tmp_path / "oris_uploads" / sid).iterdir())
    assert [p.name for p in saved] == ["pic.png"]


def test_oris_conn_fast_path_skips_schema_when_current(tmp_path, monkeypatch):
    """Once the oris tables exist and no legacy tables remain, _conn()
    skips the migration/executescript pass (sentinel SCHEMA never runs),
    while sessions keep working."""
    oris = _isolated_oris(tmp_path, monkeypatch)
    s = oris.create_session("chat")  # first _conn: full migration/init path
    monkeypatch.setattr(
        oris, "SCHEMA", "CREATE TABLE IF NOT EXISTS oris_sentinel_tbl (a INTEGER)"
    )
    loaded = oris.get_session(s["id"])  # fast path
    assert loaded["title"] == "chat"
    import sqlite3

    c = sqlite3.connect(tmp_path / "test.db")
    names = {
        r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    c.close()
    assert "oris_sentinel_tbl" not in names
    assert {
        "oris_sessions",
        "oris_messages",
        "oris_preferences",
        "oris_memory",
    } <= names


def test_probe_media_labels_audio_not_video(tmp_path):
    from app import oris

    song = tmp_path / "chapter23.mp3"
    song.write_bytes(b"not really mp3" * 64)
    label = oris._probe_media(song)
    assert label.startswith("audio"), label


def test_resolve_reference_reattaches_session_song(tmp_path, monkeypatch):
    oris = _isolated_oris(tmp_path, monkeypatch)
    song_dir = oris.oris_upload_dir("sess-audio")
    (song_dir / "chapter23.mp3").write_bytes(b"x" * 32)
    got, notes = oris._resolve_reference(
        "sess-audio", "make a video of the island and use that song", []
    )
    assert [p.name for p in got] == ["chapter23.mp3"]
    assert any("soundtrack" in n for n in notes)
    # no audio words -> nothing is attached out of thin air
    got2, _ = oris._resolve_reference("sess-audio", "make a video of a cat", [])
    assert got2 == []


def test_model_prompt_treats_audio_as_soundtrack(monkeypatch):
    """The plan prompt teaches the model our audio rule: audio attachments
    ride along as soundtracks — audio alone never forces recreate/i2v."""
    from app import oris

    fake = _script_model(
        monkeypatch,
        json.dumps(
            {
                "reply": "Making it with the song.",
                "steps": [
                    {
                        "tool": "generate_video",
                        "params": {"mode": "text_to_video", "prompt": "a lighthouse"},
                    }
                ],
            }
        ),
    )
    plan, _label = oris.MODEL.plan(
        "make a video of a lighthouse with this song", [Path("theme.mp3")]
    )
    assert "soundtrack" in fake.calls[0][0]["content"]  # the audio rule is taught
    gen = [s for s in plan["steps"] if s["tool"] == "generate_video"]
    assert gen and gen[0]["params"]["mode"] == "text_to_video"


def test_agent_song_attachment_rides_along_and_can_be_reused(monkeypatch):
    with TestClient(app) as client:
        sid = new_session(client)
        _script_model(
            monkeypatch,
            _tool_turn("generate_video", mode="text_to_video", prompt="a lighthouse"),
            _final_turn("Making it with chapter.mp3 as your soundtrack."),
            _tool_turn("generate_video", mode="text_to_video", prompt="the sea"),
            _final_turn("On it — same song."),
        )
        out = send(
            client,
            sid,
            "make a video of a lighthouse with this song",
            files=[("files", ("chapter.mp3", MP3_BYTES, "audio/mpeg"))],
        )
        reply1 = out["assistant_message"]["content"]
        assert "chapter.mp3" in reply1, reply1
        gen = [s for s in out["steps"] if s["tool"] == "generate_video"][0]
        assert gen["status"] == "queued", gen
        job = wait_for(client, gen["job_id"])
        assert job["status"] == "succeeded", job
        assert "chapter.mp3" in (job.get("input_names") or []), job

        # second message, no re-upload: "that song" resolves from the session
        out2 = send(client, sid, "make another video of the sea and use that song")
        reply2 = out2["assistant_message"]["content"]
        assert "chapter.mp3" in reply2 and "soundtrack" in reply2, reply2
        gen2 = [s for s in out2["steps"] if s["tool"] == "generate_video"][0]
        assert gen2["status"] == "queued", gen2
        job2 = wait_for(client, gen2["job_id"])
        assert "chapter.mp3" in (job2.get("input_names") or []), job2


def test_model_prompts_understand_pidgin(monkeypatch):
    """Both planner prompts (single-shot plan + agent loop) instruct the
    model to interpret Nigerian Pidgin/casual shorthand and write
    generation prompts in plain English — the model does the routing now,
    so the instruction lives in its prompts, not in if-statements."""
    from app import oris

    captured = []

    def fake_chat(convo, temperature=0.3):
        captured.append([dict(m) for m in convo])
        body = json.dumps({"reply": "ok", "steps": []})
        return {"choices": [{"message": {"content": body}}]}, "scripted-model"

    monkeypatch.setattr(oris.config, "ORIS_LLM_MODEL", "scripted-model")
    monkeypatch.setattr(oris.llm, "chat", fake_chat)
    oris.MODEL.plan("Abeg make video of a woman wey dey dance", [])
    assert "Nigerian Pidgin" in captured[-1][0]["content"]
    assert "plain English" in captured[-1][0]["content"]

    def fake_final(convo, temperature=0.3):
        captured.append([dict(m) for m in convo])
        body = json.dumps({"thought": "t", "final": "done"})
        return {"choices": [{"message": {"content": body}}]}, "scripted-model"

    monkeypatch.setattr(oris.llm, "chat", fake_final)
    sid = oris.create_session("pidgin-prompt-test")["id"]
    oris.run_agent_loop(sid, "I wan copy dis video", [Path("/tmp/x.mp4")], [], {})
    assert "Nigerian Pidgin" in captured[-1][0]["content"]
    assert "plain English" in captured[-1][0]["content"]


def test_forget_memory_prefix_cannot_act_as_a_like_wildcard():
    """Ids are uuid4 hex; "%" must not match (and delete) somebody else's memory."""
    from app import oris

    keep = oris.remember_fact("keep me: vertical videos please", "preference")
    assert oris.forget_fact(memory_id="%") is None
    assert oris.forget_fact(memory_id="_%") is None
    assert oris.forget_fact(memory_id=(keep["id"][:4] + "%")) is None
    # Still remembered; and the honest 8-char prefix does work.
    assert any(r["id"] == keep["id"] for r in oris.list_memories(limit=50))
    gone = oris.forget_fact(memory_id=keep["id"][:8])
    assert gone and gone["id"] == keep["id"]
