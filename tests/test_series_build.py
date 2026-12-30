"""Series builder: written spec -> checked plan -> one series call per episode.

Uses the same live fake pipeline as tests/test_oris.py (set up by conftest).
"""
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault("DATA_DIR", str(ROOT / "data" / "test"))

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

_spec_mod_path = ROOT / "tools" / "series_build.py"
_spec = importlib.util.spec_from_file_location("series_build", _spec_mod_path)
sb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sb)


def _write(tmp_path, data):
    p = tmp_path / "series.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def _good():
    return {"series": "Seeing in 3D", "style": "dark studio, glowing point clouds",
            "episodes": [{"title": "Photos to 3D", "shots": ["orbit a mug", "cloud grows"]},
                         {"title": "Bad paths", "shots": ["straight walk"]}]}


def test_spec_loads_and_plans(tmp_path):
    spec = sb.load_spec(_write(tmp_path, _good()))
    eps = sb.plan(spec)
    assert [e["episode"] for e in eps] == [1, 2]
    assert eps[0]["shots"] == ["orbit a mug", "cloud grows"]


def test_spec_rejects_bad_input(tmp_path):
    bad_cases = [
        {"episodes": [{"shots": ["x"]}]},                       # no series title
        {"series": "S", "episodes": []},                        # no episodes
        {"series": "S", "episodes": [{"shots": []}]},           # episode without shots
        {"series": "S", "episodes": [{"shots": ["   "]}]},      # blank shot
        {"series": "S", "episodes": [{"shots": ["x"] * 13}]},   # too many shots
        {"series": "S", "mode": "video_recreate_x", "episodes": [{"shots": ["x"]}]},  # bad mode
    ]
    for data in bad_cases:
        try:
            sb.load_spec(_write(tmp_path, data))
        except ValueError:
            continue
        raise AssertionError(f"spec should have been rejected: {data}")


def test_dry_run_queues_nothing(tmp_path, capsys):
    path = _write(tmp_path, _good())
    code = sb.main([str(path), "--dry-run"])
    out = capsys.readouterr().out
    assert code == 0
    assert "2 episode(s), 3 shot(s)" in out and "Dry run: nothing was queued." in out


def test_bad_spec_exits_2(tmp_path, capsys):
    path = _write(tmp_path, {"series": "", "episodes": []})
    assert sb.main([str(path), "--dry-run"]) == 2
    assert "Spec problem" in capsys.readouterr().err


def test_series_endpoint_uses_written_shots_in_order():
    with TestClient(app) as client:
        sid = client.post("/api/oris/sessions", json={}).json()["id"]
        shots = ["orbit a mug, 30 photos appear", "point cloud grows", "final hero shot"]
        r = client.post(f"/api/oris/sessions/{sid}/series", data={
            "topic": "Seeing in 3D — Photos to 3D", "mode": "text_to_video",
            "style_prompt": "dark studio", "shot_prompts": json.dumps(shots)})
        assert r.status_code == 201, r.text
        body = r.json()
        assert [s["prompt"] for s in body["shots"]] == [f"{t} — style: dark studio" for t in shots]
        deadline = time.time() + 60
        jobs = []
        for s in body["shots"]:
            while True:
                job = client.get(f"/api/jobs/{s['job_id']}").json()
                if job["status"] in {"succeeded", "failed", "cancelled"} or time.time() > deadline:
                    break
                time.sleep(0.2)
            assert job["status"] == "succeeded", job
            jobs.append(job)
        assert [j["shot_index"] for j in jobs] == [0, 1, 2]
        assert "shot_prompts" not in (jobs[0].get("settings") or {})


def test_series_endpoint_rejects_bad_shot_lists():
    with TestClient(app) as client:
        sid = client.post("/api/oris/sessions", json={}).json()["id"]
        url = f"/api/oris/sessions/{sid}/series"
        for value in ["not json", json.dumps([]), json.dumps([""]), json.dumps(["x"] * 13),
                      json.dumps({"a": 1}), json.dumps(["x" * 501])]:
            r = client.post(url, data={"topic": "t", "mode": "text_to_video", "shot_prompts": value})
            assert r.status_code == 422, (value[:20], r.text)


def test_queue_sends_each_episode_through_the_endpoint(tmp_path, monkeypatch):
    """The script's own queue() path, with HTTP calls routed to the test client."""
    monkeypatch.setattr(sb, "ROOT", tmp_path)
    with TestClient(app) as client:
        def fake_post(api, path, fields, key):
            r = client.post(path, data=fields)
            assert r.status_code == 201, r.text
            return r.json()

        def fake_session(api, key):
            return client.post("/api/oris/sessions", json={}).json()["id"]

        monkeypatch.setattr(sb, "_post", fake_post)
        monkeypatch.setattr(sb, "_create_session", fake_session)
        manifest = sb.queue(sb.load_spec(_write(tmp_path, _good())), "http://test", "")
    assert [e["episode"] for e in manifest["episodes"]] == [1, 2]
    assert [len(e["shots"]) for e in manifest["episodes"]] == [2, 1]
    saved = list((tmp_path / "data" / "series").glob("*.json"))
    assert len(saved) == 1 and json.loads(saved[0].read_text())["series"] == "Seeing in 3D"
