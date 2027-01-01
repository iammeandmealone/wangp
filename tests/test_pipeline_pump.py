"""Unit tests for the shared subprocess pump (_pump_process/_terminate_proc).

CliPipeline and TelaPipeline drive their renderers through this one helper:
it must stream output, poll cancel/timeout while the renderer is silent,
and — on every exit path (success, cancel, timeout, even a raising
progress callback) — terminate the whole process group and reap it, so a
render is never orphaned or left as a zombie.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app import config  # noqa: E402
from app.pipeline import Cancelled, PipelineError, _pump_process  # noqa: E402


def _spawn(script: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
        start_new_session=True,
    )


def _noop_progress(pct, stage):
    return None


def test_pump_success_reports_progress_and_tail():
    proc = _spawn("print('[1/2] halfway', flush=True); print('[2/2] done', flush=True); print('bye')")
    seen = []
    code, tail = _pump_process(proc, label="test",
                               progress_cb=lambda p, s: seen.append((p, s)),
                               is_cancelled=lambda: False)
    assert code == 0
    assert "bye" in tail
    assert proc.poll() is not None  # reaped
    assert any(p == 50 for p, _ in seen)  # [1/2] -> 50%
    assert any(p == 97 for p, _ in seen)  # [2/2] clamps to 97 (100 is "Done")


def test_pump_nonzero_exit_returns_code_and_tail():
    proc = _spawn("print('boom goes here', flush=True); raise SystemExit(3)")
    code, tail = _pump_process(proc, label="test", progress_cb=_noop_progress,
                               is_cancelled=lambda: False)
    assert code == 3 and "boom goes here" in tail
    assert proc.poll() is not None


def test_pump_cancel_reaps_whole_process_group(tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        f"gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(gc.pid))\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n"
    )
    proc = _spawn(script)
    with pytest.raises(Cancelled):
        _pump_process(proc, label="test", progress_cb=_noop_progress,
                      is_cancelled=lambda: pidfile.exists())
    assert proc.poll() is not None  # leader reaped (not a zombie)
    gc_pid = int(pidfile.read_text())
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            os.kill(gc_pid, 0)
        except ProcessLookupError:
            break  # grandchild died with the group
        time.sleep(0.1)
    else:
        raise AssertionError(f"grandchild {gc_pid} survived the group terminate")


def test_pump_timeout_reaps_and_reports(monkeypatch):
    monkeypatch.setattr(config, "WANGP_TIMEOUT_SECONDS", 1)
    proc = _spawn("import time; print('starting', flush=True); time.sleep(60)")
    with pytest.raises(PipelineError, match="timed out after 1s"):
        _pump_process(proc, label="test", progress_cb=_noop_progress,
                      is_cancelled=lambda: False)
    assert proc.poll() is not None


def test_pump_progress_callback_failure_still_reaps():
    proc = _spawn("import time; print('hello', flush=True); time.sleep(60)")

    def boom(pct, stage):
        raise RuntimeError("db exploded")

    with pytest.raises(RuntimeError, match="db exploded"):
        _pump_process(proc, label="test", progress_cb=boom, is_cancelled=lambda: False)
    assert proc.poll() is not None  # finally terminated + reaped the renderer


def test_pump_survives_a_stdout_flood_with_bounded_memory():
    """A chatty renderer must not grow the buffer as fast as it prints.

    The reader thread used to push into an unbounded queue: a tqdm refresh per
    token (or a self-repeating traceback) could exhaust memory before the
    consuming loop drained anything. The buffer keeps the newest lines, so the
    error tail is still the real tail.
    """
    from app import pipeline as _pipeline

    flood = 200 * _pipeline._MAX_PENDING_LINES
    proc = _spawn(
        "import sys\n"
        f"for i in range({flood}):\n"
        "    sys.stdout.write('spam %d\\n' % i)\n"
        "sys.stdout.write('[81/81] finished\\n')\n"
        "sys.stdout.flush()\n"
    )
    seen = []
    code, tail = _pump_process(
        proc,
        label="flood",
        progress_cb=lambda p, s: seen.append((p, s)),
        is_cancelled=lambda: False,
    )
    assert code == 0 and proc.poll() is not None
    # The last progress line still arrives, and the tail is the real tail.
    assert any(p == 97 for p, _ in seen)
    assert tail.rstrip().endswith("[81/81] finished")
    assert _pipeline._MAX_PENDING_LINES <= 4000  # the cap is a small constant
