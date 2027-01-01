"""Oris agent-loop tests: the Claude-style iterative tool-use loop
(think -> tool -> observe -> ...) and OpenCode-style agent profiles.

The LLM transport (app.llm.chat) is scripted — the real OpenAI-compatible
HTTP layer is covered in test_llm.py. Everything downstream of the script
is real: registry dispatch, tool execution, preflight, message storage.
No WanGP generation is queued except where a tool errors/needs input first.
"""

import copy
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

import pytest  # noqa: E402

from app import oris  # noqa: E402


def _session():
    return oris.create_session("loop-test")["id"]


class ScriptedChat:
    """Drop-in for llm.chat: replays queued JSON decisions, records convos."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.calls = []

    def __call__(self, messages, temperature=0.3):
        self.calls.append(copy.deepcopy(messages))
        content = self.turns.pop(0)  # IndexError if the loop over-calls: loud failure
        return {"choices": [{"message": {"content": content}}]}, "scripted-model"


@pytest.fixture
def scripted(monkeypatch):
    monkeypatch.setattr(oris.config, "ORIS_LLM_MODEL", "scripted-model")

    def install(*turns):
        fake = ScriptedChat(*turns)
        monkeypatch.setattr(oris.llm, "chat", fake)
        return fake

    return install


def _tool(name, **params):
    return json.dumps({"thought": "t", "tool": name, "params": params})


def _final(text):
    return json.dumps({"thought": "t", "final": text})


def test_registry_profiles_and_permissions_are_consistent():
    assert {d["name"] for d in oris.TOOL_DEFS} == oris.TOOL_NAMES
    assert not (oris.MUTATING_TOOLS & oris.READONLY_TOOLS)
    assert oris.MUTATING_TOOLS | oris.READONLY_TOOLS == oris.TOOL_NAMES
    for profile in oris.AGENT_PROFILES.values():
        assert profile["tools"] <= oris.TOOL_NAMES
    assert oris.AGENT_PROFILES["media"]["tools"] == oris.READONLY_TOOLS
    schema = oris.tool_schema_text("media")
    assert "check_job(job_id)" in schema and "generate_video(" not in schema
    assert "generate_video(" in oris.tool_schema_text("general")


def test_loop_chains_tools_then_finishes(scripted):
    fake = scripted(
        _tool("plan_shots", topic="a lighthouse in a storm", shot_count=2),
        _tool("list_templates"),
        _final("Planned 2 shots; templates are attached above."),
    )
    sid = _session()
    reply, steps, planner = oris.run_agent_loop(
        sid, "plan shots and show templates", [], [], {}
    )
    assert planner == "llm-loop:scripted-model"
    assert [st["tool"] for st in steps] == ["plan_shots", "list_templates"]
    assert all(st["status"] == "done" for st in steps)
    assert all(
        st["thought"] == "t" for st in steps
    )  # model's reasoning kept on the step
    assert reply == "Planned 2 shots; templates are attached above."
    # the second turn saw the first tool's real result (observation feedback)
    second = fake.calls[1]
    assert "Planned 2 shot(s)" in second[-1]["content"]
    # system prompt carries registry-generated schemas
    assert "plan_shots(topic, shot_count)" in fake.calls[0][0]["content"]


def test_loop_recovers_from_unknown_tool(scripted):
    scripted(_tool("fly_to_moon"), _final("I can't do that, but here's the job list."))
    sid = _session()
    reply, steps, _ = oris.run_agent_loop(sid, "fly me to the moon", [], [], {})
    assert steps[0]["status"] == "error" and "fly_to_moon" in steps[0]["summary"]
    assert reply == "I can't do that, but here's the job list."


def test_loop_profile_blocks_mutating_tools(scripted):
    fake = scripted(
        _tool("generate_video", prompt="x"), _final("Read-only mode: no generation.")
    )
    sid = _session()
    reply, steps, _ = oris.run_agent_loop(
        sid, "make a video", [], [], {}, profile="media"
    )
    assert steps[0]["status"] == "error" and "not available" in steps[0]["summary"]
    assert "generate_video(" not in fake.calls[0][0]["content"]
    assert reply == "Read-only mode: no generation."


def test_loop_needs_input_short_circuits_to_a_question(scripted):
    fake = scripted(
        _tool("generate_video", mode="image_to_video", prompt="animate this")
    )
    sid = _session()
    reply, steps, _ = oris.run_agent_loop(sid, "animate this image", [], [], {})
    assert steps[0]["status"] == "needs_input"
    assert "Attach a start image" in reply
    assert len(fake.calls) == 1  # no wasted model turns after the blocker


def test_loop_max_steps_synthesizes_from_observations(scripted):
    scripted(
        _tool("list_jobs"), _tool("list_jobs"), _tool("list_jobs"), _tool("list_jobs")
    )
    sid = _session()
    reply, steps, _ = oris.run_agent_loop(sid, "jobs?", [], [], {}, max_steps=3)
    assert len(steps) == 3
    assert "Recent jobs" in reply  # synthesized from the last observation


def test_loop_without_a_model_replies_with_setup_help(monkeypatch):
    monkeypatch.setattr(oris.config, "ORIS_LLM_MODEL", "")
    sid = _session()
    reply, steps, planner = oris.run_agent_loop(sid, "hi", [], [], {})
    assert planner == "model-unconfigured"
    assert steps == [] and "Setup" in reply  # no model, no local rules: honest help


def test_handle_message_uses_loop_and_persists_steps(scripted):
    scripted(_tool("list_templates"), _final("Here are the templates."))
    sid = _session()
    out = oris.handle_message(sid, "What templates do you have?", [])
    assert out["planner"] == "llm-loop:scripted-model"
    assert out["assistant_message"]["content"].startswith("Here are the templates.")
    assert out["steps"][0]["tool"] == "list_templates"
    saved = oris.get_session(sid)
    assert saved["messages"][-1]["steps"][0]["tool"] == "list_templates"


def test_call_tool_is_the_composition_primitive():
    sid = _session()
    r = oris.call_tool(sid, "plan_shots", {"topic": "desert dawn", "shot_count": 2}, [])
    assert r["status"] == "done" and len(r["shots"]) == 2
    bad = oris.call_tool(sid, "nope_tool", {}, [])
    assert bad["status"] == "error" and "nope_tool" in bad["summary"]


def test_loop_emits_thought_and_tool_events_in_order(scripted):
    scripted(
        _tool("list_templates"),
        _tool("list_jobs"),
        _final("All done."),
    )
    sid = _session()
    events = []
    reply, steps, _ = oris.run_agent_loop(
        sid, "templates and jobs please", [], [], {}, on_event=events.append
    )
    assert [e["type"] for e in events] == [
        "thought",
        "tool",
        "thought",
        "tool",
        "thought",
    ]
    assert events[1]["step"]["tool"] == "list_templates"
    assert events[3]["step"]["tool"] == "list_jobs"
    assert reply == "All done." and len(steps) == 2


def test_loop_honours_cancel_event_between_turns(scripted):
    import threading

    cancel = threading.Event()

    def chat_that_cancels(messages, temperature=0.3):
        cancel.set()  # user hits Stop during the first model turn
        return {
            "choices": [{"message": {"content": _tool("list_jobs")}}]
        }, "scripted-model"

    import app.oris as _o

    orig = _o.llm.chat
    _o.llm.chat = chat_that_cancels
    try:
        sid = _session()
        reply, steps, _ = oris.run_agent_loop(
            sid, "jobs?", [], [], {}, cancel_event=cancel
        )
    finally:
        _o.llm.chat = orig
    assert len(steps) == 1 and steps[0]["tool"] == "list_jobs"  # first call finished…
    assert (
        "Recent jobs" in reply
    )  # …then the loop stopped and synthesized, no second turn


def test_wait_for_job_tool_reports_deleted_job(monkeypatch):
    # deleted mid-wait: an error result naming the deletion, not a spin to
    # the deadline ending in a misleading "still running" summary
    from app import db

    calls = {"n": 0}

    def fake_get(jid):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"id": jid, "status": "running", "outputs": []}
        return None

    monkeypatch.setattr(db, "get_job", fake_get)
    res = oris.call_tool(
        _session(), "wait_for_job", {"job_id": "abc12345", "timeout_s": 30}, [], {}
    )
    assert res["status"] == "error" and "deleted" in res["summary"]
