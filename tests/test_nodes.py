"""Antwan Nodes: block validation, execution and the run/graph API.

The language tests use a fake executor (no GPU, no queue). The API tests
run a real graph end to end through the routes with the fake executor swapped
in, so the status flow (queued -> running -> succeeded/failed) is exercised.
"""

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

from app import nodes  # noqa: E402


def B(kind, **params):
    return {"kind": kind, "params": params}


GOOD = [
    B("start"),
    B("prompt", text="a fox in snow"),
    B("generate", length=49),
    B("frame", seconds=2),
    B("output"),
]


class FakeExecutor:
    def __init__(
        self, status="succeeded", outputs=("/data/out/v1.mp4",), still_ok=True
    ):
        self.status, self.outputs, self.still_ok = status, list(outputs), still_ok
        self.calls = []

    def queue_video(self, mode, prompt, params, attachments):
        self.calls.append(("queue", mode, prompt, dict(params), list(attachments)))
        return f"job{len(self.calls)}"

    def wait(self, job_id):
        return {
            "id": job_id,
            "status": self.status,
            "outputs": list(self.outputs),
            "error": "boom" if self.status == "failed" else "",
        }

    def still(self, video, seconds):
        self.calls.append(("still", video, seconds))
        return f"{video}.frame.png" if self.still_ok else ""


# ---------------------------------------------------------------- validation


def test_good_graph_passes_and_defaults_fill_in():
    res = nodes.check(GOOD)
    assert res["ok"], res["errors"]
    gen = res["blocks"][2]["params"]
    assert gen == {"length": 49, "resolution": "832x480"}
    assert res["blocks"][3]["params"]["seconds"] == 2.0


@pytest.mark.parametrize(
    "blocks, fragment",
    [
        ([B("prompt", text="x"), B("output")], "first block must be 'When started'"),
        ([B("start"), B("start"), B("output")], "only be the first block"),
        (
            [B("start"), B("prompt", text="x"), B("output"), B("prompt", text="y")],
            "Finish must be the last block",
        ),
        ([B("start"), B("output"), B("output")], "only one Finish"),
        ([B("start"), B("prompt", text="x")], "add a Finish block"),
        ([B("start"), B("teleport"), B("output")], "unknown block kind"),
        (
            [B("start"), B("prompt", text="x", colour="red"), B("output")],
            "unknown parameter 'colour'",
        ),
        ([B("start"), B("prompt", text="   "), B("output")], "text is required"),
        (
            [B("start"), B("prompt", text="x"), B("generate", length=500), B("output")],
            "at most 161",
        ),
        (
            [
                B("start"),
                B("prompt", text="x"),
                B("generate", resolution="4K"),
                B("output"),
            ],
            "one of",
        ),
        (
            [
                B("start"),
                B("prompt", text="x"),
                B("frame", seconds="soon"),
                B("output"),
            ],
            "must be a number",
        ),
        (
            [B("start"), B("prompt", text="x"), B("frame", seconds=1), B("output")],
            "needs video from the block above",
        ),
        ([B("start"), B("generate"), B("output")], "needs a Prompt block above"),
        (
            [
                B("start"),
                B("prompt", text="x"),
                B("generate"),
                B("chain"),
                B("frame", seconds=1),
                B("output"),
            ],
            None,
        ),
    ],
)
def test_rule_violations_name_the_block(blocks, fragment):
    res = nodes.check(blocks)
    if fragment is None:
        assert res["ok"], res["errors"]
        return
    assert not res["ok"]
    assert any(fragment in e["message"] for e in res["errors"]), res["errors"]


def test_error_points_at_the_offending_block_index():
    res = nodes.check(
        [B("start"), B("prompt", text="x"), B("frame", seconds=1), B("output")]
    )
    assert res["errors"][0]["block"] == 2


def test_block_limit():
    blocks = [B("start")] + [B("prompt", text="x")] * nodes.MAX_BLOCKS + [B("output")]
    assert any("at most" in e["message"] for e in nodes.check(blocks)["errors"])


def test_image_flow_uses_image_to_video():
    res = nodes.check(
        [
            B("start"),
            B("prompt", text="x"),
            B("generate"),
            B("frame", seconds=1),
            B("generate"),
            B("output"),
        ]
    )
    assert res["ok"], res["errors"]


def test_chain_after_generate_remakes_video():
    res = nodes.check(
        [B("start"), B("prompt", text="x"), B("generate"), B("chain"), B("output")]
    )
    assert res["ok"], res["errors"]


# ---------------------------------------------------------------- execution


def test_run_text_to_video_then_still():
    ex = FakeExecutor()
    out = nodes.run(GOOD, ex)
    assert ex.calls[0] == (
        "queue",
        "text_to_video",
        "a fox in snow",
        {"length": 49, "resolution": "832x480"},
        [],
    )
    assert ex.calls[1] == ("still", "/data/out/v1.mp4", 2.0)
    assert out["output"] == {"kind": "image", "path": "/data/out/v1.mp4.frame.png"}
    assert [s["status"] for s in out["steps"]][-1] == "done"


def test_run_image_to_video_passes_the_still_as_attachment():
    blocks = [
        B("start"),
        B("prompt", text="x"),
        B("generate"),
        B("frame", seconds=1),
        B("generate"),
        B("output"),
    ]
    ex = FakeExecutor()
    nodes.run(blocks, ex)
    second = [c for c in ex.calls if c[0] == "queue"][1]
    assert second[1] == "image_to_video" and second[4] == ["/data/out/v1.mp4.frame.png"]


def test_failed_generation_stops_with_block_index_and_trace():
    ex = FakeExecutor(status="failed")
    with pytest.raises(nodes.NodeError) as e:
        nodes.run(GOOD, ex)
    assert e.value.block == 2 and "boom" in e.value.message


def test_no_output_is_an_error():
    with pytest.raises(nodes.NodeError, match="no video"):
        nodes.run(GOOD, FakeExecutor(outputs=()))


def test_unreadable_frame_is_an_error_at_that_block():
    with pytest.raises(nodes.NodeError) as e:
        nodes.run(GOOD, FakeExecutor(still_ok=False))
    assert e.value.block == 3


def test_run_refuses_an_invalid_graph_before_any_call():
    ex = FakeExecutor()
    with pytest.raises(nodes.NodeError):
        nodes.run([B("start"), B("generate"), B("output")], ex)
    assert ex.calls == []


def test_progress_events_are_streamed():
    seen = []
    nodes.run(GOOD, FakeExecutor(), log=seen.append)
    assert [e["kind"] for e in seen] == [
        "start",
        "prompt",
        "generate",
        "generate",
        "frame",
        "output",
    ]


# ---------------------------------------------------------------- API


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main

    monkeypatch.setattr(
        nodes, "LiveExecutor", lambda instance_id=None, **kw: FakeExecutor()
    )
    return TestClient(main.app)


def _wait_run(client, run_id, headers, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/api/nodes/runs/{run_id}", headers=headers).json()
        if r["status"] != "running":
            return r
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_kinds_endpoint_lists_the_blocks(client):
    kinds = client.get("/api/nodes/kinds").json()["kinds"]
    assert {"start", "prompt", "generate", "frame", "chain", "output"} <= set(kinds)


def test_save_list_get_delete_graph_per_instance(client):
    h = {"X-Instance-Id": "nodes-test-a"}
    saved = client.post(
        "/api/nodes/graphs", json={"name": "Fox", "blocks": GOOD}, headers=h
    ).json()
    gid = saved["graph"]["id"]
    assert saved["check"]["ok"]
    assert any(
        g["id"] == gid
        for g in client.get("/api/nodes/graphs", headers=h).json()["graphs"]
    )
    other = {"X-Instance-Id": "nodes-test-b"}
    assert client.get(f"/api/nodes/graphs/{gid}", headers=other).status_code == 404
    assert client.delete(f"/api/nodes/graphs/{gid}", headers=h).status_code == 204
    assert client.get(f"/api/nodes/graphs/{gid}", headers=h).status_code == 404


def test_draft_with_errors_can_be_saved_but_not_run(client):
    h = {"X-Instance-Id": "nodes-test-draft"}
    draft = client.post(
        "/api/nodes/graphs",
        json={"name": "Draft", "blocks": [B("start"), B("generate"), B("output")]},
        headers=h,
    ).json()
    assert draft["check"]["ok"] is False
    run = client.post(f"/api/nodes/graphs/{draft['graph']['id']}/run", headers=h)
    assert run.status_code == 422


def test_run_end_to_end_succeeds(client):
    h = {"X-Instance-Id": "nodes-test-run"}
    gid = client.post(
        "/api/nodes/graphs", json={"name": "Run me", "blocks": GOOD}, headers=h
    ).json()["graph"]["id"]
    started = client.post(f"/api/nodes/graphs/{gid}/run", headers=h)
    assert started.status_code == 202
    done = _wait_run(client, started.json()["id"], h)
    assert done["status"] == "succeeded"
    assert done["output"]["kind"] == "image"
    assert done["steps"][-1]["kind"] == "output"


def test_run_failure_is_reported_on_the_run(client, monkeypatch):
    monkeypatch.setattr(
        nodes,
        "LiveExecutor",
        lambda instance_id=None, **kw: FakeExecutor(status="failed"),
    )
    h = {"X-Instance-Id": "nodes-test-fail"}
    gid = client.post(
        "/api/nodes/graphs", json={"name": "Fail", "blocks": GOOD}, headers=h
    ).json()["graph"]["id"]
    run_id = client.post(f"/api/nodes/graphs/{gid}/run", headers=h).json()["id"]
    done = _wait_run(client, run_id, h)
    assert done["status"] == "failed" and done["error"]["block"] == 2


def test_run_is_scoped_to_its_instance(client):
    h = {"X-Instance-Id": "nodes-test-own"}
    gid = client.post(
        "/api/nodes/graphs", json={"name": "Mine", "blocks": GOOD}, headers=h
    ).json()["graph"]["id"]
    run_id = client.post(f"/api/nodes/graphs/{gid}/run", headers=h).json()["id"]
    _wait_run(client, run_id, h)
    assert (
        client.get(
            f"/api/nodes/runs/{run_id}", headers={"X-Instance-Id": "nodes-test-x"}
        ).status_code
        == 404
    )


def test_run_output_streams_only_files_inside_outputs(client):
    from app import config, db

    folder = config.OUTPUT_DIR / "nodes-test-output"
    folder.mkdir(parents=True, exist_ok=True)
    still = folder / "frame.png"
    still.write_bytes(b"\x89PNG-test")
    run_row = db.create_run("nodes-test-media", "graph-x")
    db.update_run(
        run_row["id"], status="succeeded", output={"kind": "image", "path": str(still)}
    )
    ok = client.get(f"/api/nodes/runs/{run_row['id']}/output")
    assert ok.status_code == 200 and ok.content == b"\x89PNG-test"

    # a path outside the outputs/uploads folders must never be served
    secret = config.DATA_DIR / "nodes-test-secret.txt"
    secret.write_text("nope")
    db.update_run(run_row["id"], output={"kind": "image", "path": str(secret)})
    assert client.get(f"/api/nodes/runs/{run_row['id']}/output").status_code == 404
    # traversal via the stored path is resolved away first
    db.update_run(
        run_row["id"],
        output={
            "kind": "image",
            "path": str(folder / ".." / ".." / "nodes-test-secret.txt"),
        },
    )
    assert client.get(f"/api/nodes/runs/{run_row['id']}/output").status_code == 404
    # malformed run ids never reach the database
    assert client.get("/api/nodes/runs/..%2Fetc/output").status_code == 404


def test_interrupted_runs_are_failed_on_restart():
    from app import db

    run_row = db.create_run("nodes-test-restart", "graph-y")
    assert db.get_run(run_row["id"], "nodes-test-restart")["status"] == "running"
    db.fail_interrupted_runs()
    done = db.get_run(run_row["id"], "nodes-test-restart")
    assert done["status"] == "failed" and "restarted" in done["error"]["message"]


class _TimeoutExecutor:
    """Executor whose wait() times out with no block index, as LiveExecutor does."""

    def queue_video(self, mode, prompt, params, attachments):
        return "job"

    def wait(self, job_id):
        raise nodes.NodeError("the generation took too long", None)

    def still(self, video, seconds):
        return ""


def test_timeout_from_executor_is_attributed_to_the_generate_block():
    blocks = [
        {"kind": "start", "params": {}},
        {"kind": "prompt", "params": {"text": "a fox running"}},
        {"kind": "generate", "params": {"length": 49, "resolution": "832x480"}},
        {"kind": "output", "params": {}},
    ]
    with pytest.raises(nodes.NodeError) as info:
        nodes.run(blocks, _TimeoutExecutor())
    assert info.value.block == 2
    assert info.value.to_dict() == {
        "message": "the generation took too long",
        "block": 2,
    }


# --------------------------------------------------------------------------- #
# Hardening: malformed graphs degrade to clean NodeErrors / check() results,
# never raw TypeError/ValueError escapes; scheduler ticks are per-graph
# contained so one bad graph can't starve the rest.
# --------------------------------------------------------------------------- #
def test_check_never_raises_on_garbage():
    garbage = [
        None,
        "nope",
        42,
        [{"kind": ["start"]}],  # unhashable kind (JSON list) — used to TypeError
        [{"kind": "start", "params": {"x": 1}}],  # unknown param on start
        [{"kind": "start"}, {"kind": "prompt", "params": {"text": {"a": 1}}}],
    ]
    for g in garbage:
        result = nodes.check(g)
        assert result["ok"] is False and result["errors"], g


def test_coerce_rejects_bool_and_nan():
    def gen(**params):
        return [B("start"), B("prompt", text="x"), B("generate", **params), B("output")]

    assert nodes.check(gen(length=True))["ok"] is False  # bool is not a number here
    assert nodes.check(gen(length="4x"))["ok"] is False

    def frame_graph(seconds):
        return [
            B("start"),
            B("prompt", text="x"),
            B("generate"),
            B("frame", seconds=seconds),
            B("output"),
        ]

    # NaN comparisons are all False, so it used to slip past min/max entirely
    assert nodes.check(frame_graph("nan"))["ok"] is False
    assert nodes.check(frame_graph("inf"))["ok"] is False
    assert nodes.check(frame_graph(2))["ok"] is True


def test_normalize_mixed_param_keys_and_long_id():
    with pytest.raises(nodes.NodeError):
        nodes.normalize([{"kind": "start", "params": {1: "x", "zz": 1}}])
    with pytest.raises(nodes.NodeError):
        nodes.normalize([{"id": "x" * 200, "kind": "start"}])


def test_first_output_requires_real_list():
    job = {"status": "succeeded", "outputs": ["a.mp4", "b.mp4"]}
    assert nodes._first_output(job, 0) == "b.mp4"  # last output wins (existing rule)
    for bad in ("b.mp4", None, 42, []):
        with pytest.raises(nodes.NodeError):
            nodes._first_output({"status": "succeeded", "outputs": bad}, 0)


def test_live_executor_clamps_poll_and_timeout():
    assert nodes.LiveExecutor("i", poll_s=0).poll_s == 0.05
    assert nodes.LiveExecutor("i", poll_s="bogus").poll_s == 2.0
    assert nodes.LiveExecutor("i", timeout_s=-5).timeout_s == 0.0
    assert nodes.LiveExecutor("i", timeout_s="bogus").timeout_s == 3600


def test_tick_schedules_one_bad_graph_does_not_starve_others(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app import db

    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    good_blocks = [B("start"), B("prompt", text="x"), B("generate"), B("output")]
    graphs = [
        {
            "id": "bad",
            "instance_id": "i1",
            "schedule_cron": "* * * * *",
            "schedule_enabled": 1,
            "blocks": good_blocks,
            "updated_at": past,
        },
        {
            "id": "good",
            "instance_id": "i1",
            "schedule_cron": "* * * * *",
            "schedule_enabled": 1,
            "blocks": good_blocks,
            "updated_at": past,
        },
    ]
    fired_marks, started = [], []

    def mark(gid, when):
        if gid == "bad":
            raise RuntimeError("db exploded for bad graph")
        fired_marks.append(gid)

    monkeypatch.setattr(db, "list_scheduled_graphs", lambda: graphs)
    monkeypatch.setattr(db, "mark_schedule_fired", mark)
    monkeypatch.setattr(db, "graph_has_running_run", lambda gid: False)
    monkeypatch.setattr(
        nodes, "start_run", lambda inst, gid, blocks: started.append(gid)
    )

    assert nodes.tick_schedules() == ["good"]
    assert fired_marks == ["good"] and started == ["good"]


def test_live_executor_wait_fails_fast_when_job_deleted(monkeypatch):
    # a job deleted while queued/running must fail the wait immediately —
    # not spin until the (hour-long default) deadline and then misreport
    # it as a timeout
    import time

    import app.db as db

    monkeypatch.setattr(db, "get_job", lambda job_id: None)
    ex = nodes.LiveExecutor("i", poll_s=0.05, timeout_s=30)
    started = time.monotonic()
    with pytest.raises(nodes.NodeError, match="deleted"):
        ex.wait("gone-job")
    assert time.monotonic() - started < 5
