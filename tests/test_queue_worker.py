"""Queue worker resilience: the loop must survive transient failures."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

from app import queue_worker as qw  # noqa: E402


def test_worker_loop_survives_transient_db_errors(monkeypatch):
    calls = {"n": 0}

    def flaky_next():
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("database is locked")
        qw._stop.set()
        return None

    monkeypatch.setattr(qw.db, "claim_next_job", flaky_next)
    sleeps = []
    monkeypatch.setattr(qw.time, "sleep", lambda s: sleeps.append(s))
    qw._stop.clear()
    qw._loop()  # must return via _stop, not raise
    assert calls["n"] == 3
    assert 1 in sleeps  # backed off after the failures


def test_failure_message_shows_our_pipeline_text_and_hides_internals():
    from app.pipeline import PipelineError

    assert (
        qw.failure_message(
            PipelineError("Live video_recreate needs an uploaded reference video")
        )
        == "Live video_recreate needs an uploaded reference video"
    )
    leak = qw.failure_message(KeyError("/root/secret/path.py: internal detail"))
    assert leak == qw.UNEXPECTED_FAILURE
    assert "secret" not in leak and "KeyError" not in leak


def test_failed_job_stores_the_friendly_message(monkeypatch):
    class Boom:
        def run(self, *a, **k):
            raise ValueError("stack trace text /opt/wangp/x.py")

    stored = {}
    monkeypatch.setattr(qw, "get_pipeline", lambda job=None: Boom())
    monkeypatch.setattr(qw.db, "update_job", lambda jid, **kw: stored.update(kw))
    monkeypatch.setattr(qw, "_is_cancelled", lambda jid: False)
    qw.run_job({"id": "j1", "inputs": []})
    assert stored["status"] == "failed"
    assert stored["error"] == qw.UNEXPECTED_FAILURE


def test_run_job_early_failure_marks_failed_not_stuck(monkeypatch, tmp_path):
    """If marking the job running (or resolving its output dir) fails, the
    job must end 'failed' via the normal handler — not stranded, and the
    exception must not escape run_job."""
    updates = []

    def flaky_update(job_id, **kw):
        updates.append(kw)
        if len(updates) == 1:
            raise RuntimeError("database is locked")  # the 'running' mark fails

    monkeypatch.setattr(qw.db, "update_job", flaky_update)
    monkeypatch.setattr(qw.db, "job_output_dir", lambda jid: tmp_path)
    ran = []

    class FakePipeline:
        def run(self, *a):
            ran.append(True)
            return []

    monkeypatch.setattr(qw, "get_pipeline", lambda job=None: FakePipeline())
    qw.run_job({"id": "job-early", "inputs": []})  # must not raise
    assert ran == []  # pipeline never started
    assert updates[-1].get("status") == "failed"
    assert updates[-1].get("error") == qw.UNEXPECTED_FAILURE


def test_run_job_success_path_marks_succeeded(monkeypatch, tmp_path):
    updates = []
    monkeypatch.setattr(qw.db, "update_job", lambda jid, **kw: updates.append(kw))
    monkeypatch.setattr(qw.db, "job_output_dir", lambda jid: tmp_path)

    class FakePipeline:
        def run(self, job, inputs, out_dir, progress_cb, is_cancelled):
            progress_cb(50, "Working")
            return [tmp_path / "out.mp4"]

    monkeypatch.setattr(qw, "get_pipeline", lambda job=None: FakePipeline())
    qw.run_job({"id": "job-ok", "inputs": []})
    assert updates[-1]["status"] == "succeeded"
    assert updates[-1]["outputs"] == [str(tmp_path / "out.mp4")]


def test_workers_from_env_clamps():
    import app.config as cfg

    assert cfg._workers_from_env(None) == 1
    assert cfg._workers_from_env("") == 1
    assert cfg._workers_from_env("bogus") == 1
    assert cfg._workers_from_env("3") == 3
    assert cfg._workers_from_env("0") == 1
    assert cfg._workers_from_env("-2") == 1
    assert cfg._workers_from_env("99") == 8


def _isolated_db(tmp_path, monkeypatch):
    import app.config as cfg

    monkeypatch.setattr(cfg, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    return cfg


def test_claim_next_job_never_double_claims(tmp_path, monkeypatch):
    """Pool threads racing on the queue claim each job exactly once."""
    import threading
    from app import db

    _isolated_db(tmp_path, monkeypatch)
    created = [
        db.create_job(mode="text_to_video", prompt=f"p{i}")["id"] for i in range(6)
    ]
    claimed: list[str] = []
    lock = threading.Lock()

    def drain():
        while True:
            job = db.claim_next_job()
            if job is None:
                return
            with lock:
                claimed.append(job["id"])

    threads = [threading.Thread(target=drain) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(claimed) == sorted(created)
    assert len(claimed) == len(set(claimed))
    assert all(db.get_job(j)["status"] == "running" for j in created)


def test_worker_pool_runs_jobs_concurrently(tmp_path, monkeypatch):
    import threading
    import time
    from app import db

    cfg = _isolated_db(tmp_path, monkeypatch)
    monkeypatch.setattr(cfg, "WORKERS", 3)
    state = {"now": 0, "peak": 0}
    lock = threading.Lock()

    class SlowPipe:
        def run(self, job, input_paths, output_dir, progress_cb, is_cancelled):
            with lock:
                state["now"] += 1
                state["peak"] = max(state["peak"], state["now"])
            time.sleep(0.5)
            with lock:
                state["now"] -= 1
            return []

    monkeypatch.setattr(qw, "get_pipeline", lambda job=None: SlowPipe())
    ids = [db.create_job(mode="text_to_video", prompt=f"s{i}")["id"] for i in range(6)]
    qw.start_worker()
    try:
        assert qw.workers_alive() == 3
        assert qw._configured_workers() == 3
        deadline = time.time() + 30
        while time.time() < deadline:
            if all(db.get_job(j)["status"] == "succeeded" for j in ids):
                break
            time.sleep(0.1)
        assert all(db.get_job(j)["status"] == "succeeded" for j in ids)
        assert state["peak"] >= 2  # jobs genuinely overlapped, not serialized
    finally:
        qw.stop_worker()
    assert qw.workers_alive() == 0


def test_health_reports_worker_pool(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app

    monkeypatch.setattr(qw.config, "WORKERS", 2)
    with TestClient(app) as client:
        queue = client.get("/api/health").json()["queue"]
    assert queue["workers"] == 2
    assert queue["workers_alive"] == 2  # lifespan started the 2-thread pool
    assert queue["worker_alive"] is True  # legacy bool kept working


def test_run_job_mixes_attached_song_into_the_output(monkeypatch, tmp_path):
    """A job with an audio input finishes with the song mixed onto its
    video output — same filename — via the central worker seam."""
    import subprocess

    import pytest

    imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    video = tmp_path / "out.mp4"
    subprocess.run(
        [
            exe,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=160x90:d=1:r=12",
            "-pix_fmt",
            "yuv420p",
            str(video),
        ],
        check=True,
        capture_output=True,
    )
    audio = tmp_path / "chapter.mp3"
    subprocess.run(
        [exe, "-y", "-f", "lavfi", "-i", "sine=frequency=220:d=1", str(audio)],
        check=True,
        capture_output=True,
    )
    updates = []
    monkeypatch.setattr(qw.db, "update_job", lambda jid, **kw: updates.append(kw))
    monkeypatch.setattr(qw.db, "job_output_dir", lambda jid: tmp_path)

    class FakePipeline:
        def run(self, job, inputs, out_dir, progress_cb, is_cancelled):
            return [video]

    monkeypatch.setattr(qw, "get_pipeline", lambda job=None: FakePipeline())
    qw.run_job({"id": "job-song", "inputs": [str(audio)]})
    assert updates[-1]["status"] == "succeeded"
    assert updates[-1]["outputs"] == [str(video)]  # name unchanged
    assert video.name == "out.mp4"
    probe = subprocess.run([exe, "-i", str(video)], capture_output=True, text=True)
    assert "Audio:" in probe.stderr and "Video:" in probe.stderr


def test_start_worker_spawns_threads_even_if_requeue_fails(monkeypatch):
    import app.queue_worker as qw

    qw.stop_worker()  # clean slate so the alive-guard cannot mask the spawn

    def _locked_connect(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(qw.db, "connect", _locked_connect)
    try:
        qw.start_worker()  # must not raise despite the failed requeue
        assert qw.workers_alive() >= 1
    finally:
        qw.stop_worker()
