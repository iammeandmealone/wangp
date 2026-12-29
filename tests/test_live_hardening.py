"""Fake-live pipeline process-management hardening (real processes, real ffmpeg):

- WANGP_TIMEOUT_SECONDS bounds an ffmpeg run that hangs;
- cancel during text-to-video frame writing is prompt (stdin closed before
  terminate — previously the except path waited 10s on a stdin-starved ffmpeg);
- a posix pipe death while writing frames reports ffmpeg's real exit code.
"""
import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "backend"))

import pytest  # noqa: E402
from app import config  # noqa: E402
from app.pipeline import Cancelled, PipelineError  # noqa: E402
from fake_live_pipeline import FakeLivePipeline as LivePipeline  # noqa: E402


def test_ffmpeg_timeout_bounds_hanging_process(monkeypatch):
    monkeypatch.setattr(config, "WANGP_TIMEOUT_SECONDS", 1)
    cmd = [sys.executable, "-c",
           "import sys,time; sys.stderr.write('starting to hang\\n'); sys.stderr.flush(); time.sleep(30)"]
    t0 = time.monotonic()
    with pytest.raises(PipelineError) as ei:
        LivePipeline()._run_ffmpeg(cmd, lambda p, s: None, lambda: False)
    assert time.monotonic() - t0 < 10
    assert "timed out after 1s" in str(ei.value) and "starting to hang" in str(ei.value)


def test_ffmpeg_cancel_is_prompt(monkeypatch):
    monkeypatch.setattr(config, "WANGP_TIMEOUT_SECONDS", 0)
    t0 = time.monotonic()
    with pytest.raises(Cancelled):
        LivePipeline()._run_ffmpeg(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            lambda p, s: None, lambda: time.monotonic() - t0 > 1)
    assert time.monotonic() - t0 < 10


def test_ffmpeg_broken_pipe_reports_real_exit_code(monkeypatch):
    monkeypatch.setattr(config, "WANGP_TIMEOUT_SECONDS", 0)
    cmd = [sys.executable, "-c",
           "import sys; sys.stderr.write('boom\\n'); sys.stderr.flush(); sys.exit(4)"]

    def writer(stdin):
        chunk = b"x" * 65536
        for _ in range(64):  # ~4MB: outlives the child's pipe buffer, then BrokenPipe
            stdin.write(chunk)

    with pytest.raises(PipelineError) as ei:
        LivePipeline()._run_ffmpeg(cmd, lambda p, s: None, lambda: False, stdin_writer=writer)
    assert "exit 4" in str(ei.value) and "boom" in str(ei.value)


def test_t2v_cancel_during_frame_writing_is_prompt(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WANGP_TIMEOUT_SECONDS", 0)
    job = {"id": "b" * 32, "mode": "text_to_video", "prompt": "cancel me mid-render",
           "resolution": "1280x720", "video_length": 240, "seed": 7}
    # Flip the cancel flag deterministically from the progress callback
    # (mid-render), never from wall-clock: a fast runner can finish the
    # whole render inside a timed delay and flake "DID NOT RAISE".
    state = {"cancel": False, "t": None}

    def progress(p, _stage):
        if p >= 30 and not state["cancel"]:
            state["cancel"] = True
            state["t"] = time.monotonic()

    def is_cancelled():
        return state["cancel"]

    with pytest.raises(Cancelled):
        LivePipeline().run(job, [], tmp_path / "out", progress, is_cancelled)
    # Old behaviour stalled ~10s AFTER the cancel flag, waiting on a
    # stdin-starved ffmpeg. Measure only post-flag teardown: render speed
    # must not flake this, the 10s stall still fails it.
    assert state["t"] is not None
    assert time.monotonic() - state["t"] < 5
