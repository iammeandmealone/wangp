"""Queue worker resilience: the loop must survive transient failures."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault("DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test"))

from app import queue_worker as qw  # noqa: E402


def test_worker_loop_survives_transient_db_errors(monkeypatch):
    calls = {"n": 0}

    def flaky_next():
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("database is locked")
        qw._stop.set()
        return None

    monkeypatch.setattr(qw.db, "next_queued_job", flaky_next)
    sleeps = []
    monkeypatch.setattr(qw.time, "sleep", lambda s: sleeps.append(s))
    qw._stop.clear()
    qw._loop()  # must return via _stop, not raise
    assert calls["n"] == 3
    assert 1 in sleeps  # backed off after the failures


def test_failure_message_shows_our_pipeline_text_and_hides_internals():
    from app.pipeline import PipelineError

    assert qw.failure_message(PipelineError("Live video_recreate needs an uploaded reference video")) \
        == "Live video_recreate needs an uploaded reference video"
    leak = qw.failure_message(KeyError("/root/secret/path.py: internal detail"))
    assert leak == qw.UNEXPECTED_FAILURE
    assert "secret" not in leak and "KeyError" not in leak


def test_failed_job_stores_the_friendly_message(monkeypatch):
    class Boom:
        def run(self, *a, **k):
            raise ValueError("stack trace text /opt/wangp/x.py")

    stored = {}
    monkeypatch.setattr(qw, "get_pipeline", lambda: Boom())
    monkeypatch.setattr(qw.db, "update_job", lambda jid, **kw: stored.update(kw))
    monkeypatch.setattr(qw, "_is_cancelled", lambda jid: False)
    qw.run_job({"id": "j1", "inputs": []})
    assert stored["status"] == "failed"
    assert stored["error"] == qw.UNEXPECTED_FAILURE
