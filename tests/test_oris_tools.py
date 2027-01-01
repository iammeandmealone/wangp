"""Oris tool-layer tests: execute_steps dispatch, argument resolution,
preflight validation, and params plumbing (template defaults, advanced
settings passthrough, list_jobs limit/status). Direct tool calls — no
chat/LLM involved, no worker timing assumptions beyond DB rows.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

from app import db, oris  # noqa: E402


def _session():
    return oris.create_session("tools-test")["id"]


def _run(sid, tool, params):
    return oris.execute_steps(sid, [{"tool": tool, "params": params}], [])[0]


def _plan_with_model(monkeypatch, steps, reply="ok"):
    """Script the model transport: OrisModel.plan must pass the model's
    chosen steps through (validated). Returns the captured convos."""
    import json as _json

    monkeypatch.setattr(oris.config, "ORIS_LLM_MODEL", "scripted-model")
    captured = []

    def fake_chat(convo, temperature=0.3):
        captured.append(convo)
        body = _json.dumps({"reply": reply, "steps": steps})
        return {"choices": [{"message": {"content": body}}]}, "scripted-model"

    monkeypatch.setattr(oris.llm, "chat", fake_chat)
    return captured


def test_resolve_job_explicit_id_never_falls_back_to_latest():
    sid = _session()
    job = oris._queue_job(sid, "text_to_video", {"prompt": "resolve-me"}, [])
    assert (
        oris._resolve_job({"job_id": job["id"][:6]})["id"] == job["id"]
    )  # prefix works
    assert (
        oris._resolve_job({"job_id": "zzzz-no-such-job"}) is None
    )  # explicit miss = None
    assert oris._resolve_job({})["id"] == job["id"]  # latest = just created


def test_check_job_unknown_id_reports_the_id_not_latest():
    sid = _session()
    oris._queue_job(sid, "text_to_video", {"prompt": "some job exists"}, [])
    r = _run(sid, "check_job", {"job_id": "qqqqnope"})
    assert r["status"] == "error" and "qqqqnope" in r["summary"]


def test_build_settings_tool_uses_template_defaults():
    sid = _session()
    tpl = oris.find_template("Wan Text-to-Video")
    r = _run(sid, "build_settings", {"template": "Wan Text-to-Video", "prompt": "demo"})
    assert r["status"] == "done"
    assert r["settings"]["model_type"] == tpl["model_type"] == "t2v_2_2"
    assert r["settings"]["resolution"] == tpl["defaults"]["resolution"]


def test_generate_video_passes_advanced_settings_through():
    sid = _session()
    r = _run(
        sid,
        "generate_video",
        {
            "prompt": "settings passthrough demo",
            "settings": {"denoising_strength": 0.5},
        },
    )
    assert r["status"] == "queued"
    job = db.get_job(r["job_id"])
    assert job["settings"] == {"denoising_strength": 0.5}


def test_preflight_rejects_bad_resolution_and_counts():
    pf = oris._preflight(
        "text_to_video",
        {
            "prompt": "x",
            "resolution": "big",
            "video_length": 0,
            "num_inference_steps": 0,
        },
        [],
    )
    assert not pf["ok"]
    joined = " ".join(pf["errors"])
    assert "Resolution must look like" in joined
    assert "video_length must be at least 1" in joined
    assert "num_inference_steps must be at least 1" in joined


def test_unknown_tool_names_itself_and_lists_valid_tools():
    sid = _session()
    r = _run(sid, "hail_mary", {})
    assert (
        r["status"] == "error"
        and "hail_mary" in r["summary"]
        and "plan_shots" in r["summary"]
    )


def test_list_jobs_honours_limit_and_status():
    sid = _session()
    oris._queue_job(sid, "text_to_video", {"prompt": "filt-first"}, [])
    second = oris._queue_job(sid, "text_to_video", {"prompt": "filt-second"}, [])
    r = _run(sid, "list_jobs", {"limit": 1})
    lines = r["summary"].splitlines()
    assert len(lines) == 2 and "filt-second" in lines[1]  # header + newest only
    r = _run(sid, "list_jobs", {"status": "queued", "limit": 2})
    assert "with status queued" in r["summary"]
    assert "filt-second" in r["summary"] and "filt-first" in r["summary"]
    assert second["status"] == "queued"


def test_params_int_tolerates_float_strings():
    assert oris._params_int({"n": "12.9"}, "n", 0) == 12
    assert oris._params_int({"n": 7.0}, "n", 0) == 7
    assert oris._params_int({"n": "abc"}, "n", 5) == 5
    assert oris._params_int({}, "n", 5) == 5


def test_model_wrapper_passes_list_jobs_plan_through(monkeypatch):
    _plan_with_model(
        monkeypatch, [{"tool": "list_jobs", "params": {"status": "succeeded"}}]
    )
    plan, label = oris.MODEL.plan("What jobs do I have with status succeeded?", [])
    assert label == "llm:scripted-model"
    assert plan["steps"][0]["tool"] == "list_jobs"
    assert plan["steps"][0]["params"].get("status") == "succeeded"
    # singular phrasing: the model's check_job choice passes through untouched
    _plan_with_model(monkeypatch, [{"tool": "check_job", "params": {}}])
    plan, _label = oris.MODEL.plan("Check the status of the latest job", [])
    assert plan["steps"][0]["tool"] == "check_job"
    # generation phrasing is not hijacked by the list branch
    _plan_with_model(
        monkeypatch,
        [{"tool": "generate_video", "params": {"prompt": "robots racing cars"}}],
    )
    plan, _label = oris.MODEL.plan("Make a video of robots racing cars", [])
    assert plan["steps"][0]["tool"] != "list_jobs"


def test_cancel_and_delete_job_tools():
    sid = _session()
    # queued -> cancel lands as cancelled in the DB
    job = oris._queue_job(sid, "text_to_video", {"prompt": "cancel-me"}, [])
    r = oris.call_tool(sid, "cancel_job", {"job_id": job["id"]}, [])
    assert r["status"] == "done" and db.get_job(job["id"])["status"] == "cancelled"
    # terminal -> delete removes row + dirs
    r = oris.call_tool(sid, "delete_job", {"job_id": job["id"]}, [])
    assert r["status"] == "done" and db.get_job(job["id"]) is None
    # running -> delete refused (UI parity: cancel first)
    job2 = oris._queue_job(sid, "text_to_video", {"prompt": "running-ish"}, [])
    db.update_job(job2["id"], status="running")
    r = oris.call_tool(sid, "delete_job", {"job_id": job2["id"]}, [])
    assert r["status"] == "error" and "cancel it first" in r["summary"]
    assert db.get_job(job2["id"]) is not None
    # unknown explicit id -> error naming it, never the latest job
    r = oris.call_tool(sid, "cancel_job", {"job_id": "qqqqnope"}, [])
    assert r["status"] == "error" and "qqqqnope" in r["summary"]
    # permissions: mutating, so the read-only media profile cannot reach them
    assert "cancel_job" in oris.MUTATING_TOOLS and "delete_job" in oris.MUTATING_TOOLS
    assert "cancel_job(" not in oris.tool_schema_text("media")
    assert "cancel_job(" in oris.tool_schema_text("creator")


def test_model_wrapper_passes_cancel_delete_through(monkeypatch):
    _plan_with_model(monkeypatch, [{"tool": "cancel_job", "params": {}}])
    plan, _label = oris.MODEL.plan("Cancel the latest job", [])
    assert plan["steps"][0]["tool"] == "cancel_job"
    _plan_with_model(monkeypatch, [{"tool": "delete_job", "params": {}}])
    plan, _label = oris.MODEL.plan("Delete the latest job", [])
    assert plan["steps"][0]["tool"] == "delete_job"
    # a generation choice ("stop-motion") passes through as generation,
    # never rewritten into a cancel/delete by the wrapper
    _plan_with_model(
        monkeypatch,
        [
            {
                "tool": "generate_video",
                "params": {"prompt": "a stop-motion robot at a job site"},
            }
        ],
    )
    plan, _label = oris.MODEL.plan(
        "Make a stop-motion video of a robot at a job site", []
    )
    assert all(st["tool"] not in {"cancel_job", "delete_job"} for st in plan["steps"])


def test_model_wrapper_validates_steps(monkeypatch):
    """The wrapper is the safety net between model and execution: unknown
    tools are dropped, malformed entries contained, a bogus mode coerced."""
    _plan_with_model(
        monkeypatch,
        [
            {"tool": "shell", "params": {"command": "rm -rf /"}},
            {"tool": "generate_video", "params": {"prompt": "x", "mode": "bogus-mode"}},
            "junk",
            {"tool": "list_jobs", "params": "not-a-dict"},
        ],
    )
    plan, label = oris.MODEL.plan("make a video", [])
    assert [s["tool"] for s in plan["steps"]] == ["generate_video", "list_jobs"]
    assert plan["steps"][0]["params"]["mode"] == "text_to_video"
    assert plan["steps"][1]["params"] == {}
    assert label == "llm:scripted-model"


def test_path_helpers_sanitize_traversal_ids():
    from app import config as _cfg

    p = oris.oris_upload_dir("../evil")
    assert p.parent.name == "oris_uploads"
    assert p.resolve().is_relative_to(_cfg.DATA_DIR.resolve())
    assert db.job_dir("..").resolve().is_relative_to(_cfg.UPLOAD_DIR.resolve())
    assert (
        db.job_output_dir("../../etc")
        .resolve()
        .is_relative_to(_cfg.OUTPUT_DIR.resolve())
    )
    # real uuid-hex ids pass through untouched
    assert db.job_dir("b" * 32).name == "b" * 32
    assert oris._safe_session_id("AbC_123-x") == "AbC_123-x"


def test_list_jobs_accepts_the_ui_word_completed():
    """The studio UI says 'completed'; the worker writes 'succeeded'."""
    sid = _session()
    job = oris._queue_job(sid, "text_to_video", {"prompt": "done-job"}, [])
    db.update_job(job["id"], status="succeeded", progress=100, stage="Done")
    r = _run(sid, "list_jobs", {"status": "completed"})
    assert "with status succeeded" in r["summary"] and "done-job" in r["summary"]
    # (the status word arrives via the model now; execution normalizes it)


def test_wait_for_job_treats_succeeded_as_terminal():
    sid = _session()
    job = oris._queue_job(sid, "text_to_video", {"prompt": "finished"}, [])
    db.update_job(
        job["id"],
        status="succeeded",
        progress=100,
        stage="Done",
        outputs=["/tmp/out.mp4"],
    )
    r = _run(sid, "wait_for_job", {"job_id": job["id"], "timeout_s": 5})
    assert (
        r["ok"] is True
        and r["job_status"] == "succeeded"
        and r["outputs"] == ["/tmp/out.mp4"]
    )


def test_chain_jobs_chains_from_succeeded_and_refuses_unfinished():
    sid = _session()
    src = oris._queue_job(sid, "text_to_video", {"prompt": "chain-src"}, [])
    db.update_job(
        src["id"],
        status="succeeded",
        progress=100,
        stage="Done",
        outputs=["/tmp/out.mp4"],
    )
    r = _run(sid, "chain_jobs", {"source_job_id": src["id"], "prompt": "chain-child"})
    assert r["ok"] and r["source_job_id"] == src["id"] and r["status"] == "queued"
    assert db.get_job(r["job_id"])["mode"] == "video_recreate"

    other = oris._queue_job(sid, "text_to_video", {"prompt": "chain-bad"}, [])
    r2 = _run(sid, "chain_jobs", {"source_job_id": other["id"]})
    assert r2["status"] == "error" and "queued" in r2["summary"]


def test_terminal_statuses_constant_matches_worker():
    from app.queue_worker import run_job  # noqa: F401  (import side: module importable)

    assert oris.TERMINAL_STATUSES == ("succeeded", "failed", "cancelled")
    assert "completed" not in oris.TERMINAL_STATUSES
