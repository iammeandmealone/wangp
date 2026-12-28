"""Colab bridge hardening tests — real bridge app (in-process TestClient)
running a tiny script that follows WanGP's documented CLI contract
(`python wgp.py --process settings.json --output-dir OUT`), because real
generation needs a GPU. No fake HTTP layer: real subprocesses, real files.

Covers:
- BRIDGE_JOB_TIMEOUT bounds a silent-hanging WanGP (and reaps it);
- cancel terminates AND reaps the WanGP process (pid is gone);
- failures carry WanGP's output tail;
- finished jobs are swept after the retention window (files removed),
  and token auth still gates job endpoints.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "colab"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from wangp_colab_bridge import create_app  # noqa: E402

MINI_WGP = '''
import json, os, sys, time
from pathlib import Path

def main():
    args = sys.argv[1:]
    out = Path(args[args.index("--output-dir") + 1]); out.mkdir(parents=True, exist_ok=True)
    settings = json.loads(Path(args[args.index("--process") + 1]).read_text())
    (out / "pid.txt").write_text(str(os.getpid()))
    print("[1/2] mini wan working", flush=True)
    prompt = str(settings.get("prompt", ""))
    if "hang" in prompt:
        print("going silent now", flush=True)
        time.sleep(30)
    elif "fail" in prompt:
        print("ERROR: mini wan boom", flush=True)
        sys.exit(3)
    else:
        (out / "result.mp4").write_bytes(b"mini wan output for: " + prompt.encode())
        print("[2/2] done", flush=True)

main()
'''

HEADERS = {"X-Bridge-Token": "t"}


@pytest.fixture
def wan_root(tmp_path):
    root = tmp_path / "wan"
    root.mkdir()
    (root / "wgp.py").write_text(MINI_WGP)
    return root


def _submit(client, data_dir, prompt):
    r = client.post("/bridge/jobs", headers=HEADERS,
                    data={"settings": __import__("json").dumps({"prompt": prompt})})
    assert r.status_code == 201, r.text
    return r.json()["job_id"]


def _wait(client, job_id, targets, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = client.get(f"/bridge/jobs/{job_id}", headers=HEADERS).json()
        if st["status"] in targets:
            return st
        time.sleep(0.1)
    raise AssertionError(f"job did not reach {targets}: {st}")


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _pid_of(data_dir: Path, job_id: str) -> int:
    p = data_dir / "jobs" / job_id / "out" / "pid.txt"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not p.exists():
        time.sleep(0.1)
    return int(p.read_text())


def test_bridge_timeout_bounds_hanging_wangp(wan_root, tmp_path):
    data_dir = tmp_path / "bridge"
    app = create_app(wan_root=str(wan_root), data_dir=str(data_dir), token="t", job_timeout_seconds=1)
    with TestClient(app) as client:
        t0 = time.monotonic()
        job_id = _submit(client, data_dir, "hang please")
        st = _wait(client, job_id, {"failed"})
        assert time.monotonic() - t0 < 15
        assert "timed out after 1s" in st["error"] and "going silent" in st["error"]
        assert not _pid_alive(_pid_of(data_dir, job_id))


def test_bridge_cancel_reaps_process(wan_root, tmp_path):
    data_dir = tmp_path / "bridge"
    app = create_app(wan_root=str(wan_root), data_dir=str(data_dir), token="t", job_timeout_seconds=0)
    with TestClient(app) as client:
        job_id = _submit(client, data_dir, "hang please")
        _wait(client, job_id, {"running"})
        pid = _pid_of(data_dir, job_id)
        assert _pid_alive(pid)
        r = client.post(f"/bridge/jobs/{job_id}/cancel", headers=HEADERS)
        assert r.status_code == 200
        st = _wait(client, job_id, {"cancelled"})
        assert st["status"] == "cancelled"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and _pid_alive(pid):
            time.sleep(0.1)
        assert not _pid_alive(pid)


def test_bridge_failure_tail_and_success_download(wan_root, tmp_path):
    data_dir = tmp_path / "bridge"
    app = create_app(wan_root=str(wan_root), data_dir=str(data_dir), token="t")
    with TestClient(app) as client:
        bad = _submit(client, data_dir, "fail now")
        st = _wait(client, bad, {"failed"})
        assert "code 3" in st["error"] and "mini wan boom" in st["error"]

        ok = _submit(client, data_dir, "a sunny beach")
        st = _wait(client, ok, {"succeeded"})
        assert st["outputs"] == ["result.mp4"]
        dl = client.get(f"/bridge/jobs/{ok}/outputs/result.mp4", headers=HEADERS)
        assert dl.status_code == 200 and dl.content == b"mini wan output for: a sunny beach"
        # wrong token still rejected on job endpoints
        assert client.get(f"/bridge/jobs/{ok}", headers={"X-Bridge-Token": "nope"}).status_code == 401


def test_bridge_retention_sweeps_finished_jobs(wan_root, tmp_path):
    data_dir = tmp_path / "bridge"
    app = create_app(wan_root=str(wan_root), data_dir=str(data_dir), token="t", retention_seconds=1)
    with TestClient(app) as client:
        first = _submit(client, data_dir, "first job")
        _wait(client, first, {"succeeded"})
        first_dir = data_dir / "jobs" / first
        assert first_dir.exists()
        time.sleep(1.2)
        second = _submit(client, data_dir, "second job")  # submit sweeps stale jobs
        assert client.get(f"/bridge/jobs/{first}", headers=HEADERS).status_code == 404
        assert not first_dir.exists()
        _wait(client, second, {"succeeded"})
