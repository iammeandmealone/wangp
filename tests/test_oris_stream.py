"""Streaming chat endpoint: POST /api/oris/sessions/{id}/messages/stream.

SSE `data:` frames (thought/tool/final/done) delivered live while Oris
works; the persisted messages are identical to the one-shot endpoint.
LLM transport is scripted (real tool execution downstream); with no
model configured the stream carries just the setup-help reply.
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
from fastapi.testclient import TestClient  # noqa: E402

from app import oris  # noqa: E402
from app.main import app  # noqa: E402


class ScriptedChat:
    def __init__(self, *turns):
        self.turns = list(turns)
        self.calls = []

    def __call__(self, messages, temperature=0.3):
        self.calls.append(copy.deepcopy(messages))
        return {
            "choices": [{"message": {"content": self.turns.pop(0)}}]
        }, "scripted-model"


@pytest.fixture
def client():
    return TestClient(app)


def _session_id(client):
    return client.post("/api/oris/sessions", json={}).json()["id"]


def _frames(resp_body: bytes):
    events = []
    for frame in resp_body.decode("utf-8").split("\n\n"):
        for line in frame.splitlines():
            if line.startswith("data:"):
                events.append(json.loads(line[5:].strip()))
    return events


def _tool(name, **params):
    return json.dumps({"thought": f"calling {name}", "tool": name, "params": params})


def _final(text):
    return json.dumps({"thought": "done thinking", "final": text})


def test_stream_llm_loop_events_in_order_and_persisted(client, monkeypatch):
    monkeypatch.setattr(oris.config, "ORIS_LLM_MODEL", "scripted-model")
    monkeypatch.setattr(
        oris.llm,
        "chat",
        ScriptedChat(_tool("list_templates"), _final("Here are the templates.")),
    )
    sid = _session_id(client)
    with client.stream(
        "POST",
        f"/api/oris/sessions/{sid}/messages/stream",
        data={"message": "What templates do you have?"},
    ) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        body = b"".join(r.iter_bytes())
    events = _frames(body)
    assert [e["type"] for e in events] == [
        "thought",
        "tool",
        "thought",
        "final",
        "done",
    ]
    assert events[0]["text"] == "calling list_templates"
    assert events[1]["step"]["tool"] == "list_templates"
    assert events[2]["text"] == "done thinking"
    assert events[3]["text"] == "Here are the templates."
    done = events[4]
    assert done["planner"] == "llm-loop:scripted-model"
    assert done["assistant_message"]["content"] == "Here are the templates."
    # persisted exactly like the one-shot endpoint
    saved = client.get(f"/api/oris/sessions/{sid}").json()
    assert saved["messages"][-1]["content"] == "Here are the templates."
    assert saved["messages"][-1]["steps"][0]["tool"] == "list_templates"


def test_stream_without_a_model_explains_setup(client, monkeypatch):
    monkeypatch.setattr(oris.config, "ORIS_LLM_MODEL", "")
    sid = _session_id(client)
    with client.stream(
        "POST",
        f"/api/oris/sessions/{sid}/messages/stream",
        data={"message": "What templates do you have?"},
    ) as r:
        assert r.status_code == 200
        body = b"".join(r.iter_bytes())
    events = _frames(body)
    # no model -> no tools run; just the setup-help final + done
    assert [e["type"] for e in events] == ["final", "done"]
    assert "Setup" in events[0]["text"]
    assert events[1]["planner"] == "model-unconfigured"
    assert events[1]["assistant_message"]["steps"] == []


def test_stream_unknown_session_is_404(client):
    r = client.post("/api/oris/sessions/nope/messages/stream", data={"message": "hi"})
    assert r.status_code == 404
