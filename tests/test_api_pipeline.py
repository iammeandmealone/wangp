"""ApiPipeline tests against a fake shared.api that follows the REAL
WanGP contract (docs/API.md + shared/api.py in the downloaded checkout):

- init(root, output_dir, callbacks, cli_args, console_output) — cli_args
  must be an iterable (None crashes real WanGP's WanGPSession).
- callbacks: on_progress(ProgressUpdate), on_stream(StreamMessage(stream, text))
  — the stream payload is an OBJECT, not a str.
- SessionJob: .done property, .cancel(), .result(timeout=...) raising
  TimeoutError when not ready.
- GenerationResult(success, generated_files, errors=[GenerationError(message)],
  cancelled, artifacts).
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest  # noqa: E402
from app import config  # noqa: E402
from app.pipeline import ApiPipeline, Cancelled, PipelineError  # noqa: E402

FAKE_API = '''
import json, threading, time
from pathlib import Path
from types import SimpleNamespace

def _behavior(root):
    p = Path(root) / "fake_behavior.json"
    return json.loads(p.read_text()) if p.exists() else {}

class FakeJob:
    def __init__(self, settings, callbacks, behavior, output_dir):
        self._callbacks = callbacks
        self._behavior = behavior
        self._output_dir = Path(output_dir)
        self._done = threading.Event()
        self._cancelled = threading.Event()
        self._result = None
        threading.Thread(target=self._run, daemon=True).start()
    @property
    def done(self):
        return self._done.is_set()
    def cancel(self):
        self._cancelled.set()
    def result(self, timeout=None):
        if not self._done.wait(timeout=timeout):
            raise TimeoutError("fake job not done")
        return self._result
    def _finish(self, mode):
        cb = self._callbacks
        if cb is not None:
            if hasattr(cb, "on_progress"):
                cb.on_progress(SimpleNamespace(progress=50, status="Generating",
                                               phase="sampling", current_step=2, total_steps=4))
            if hasattr(cb, "on_stream"):
                cb.on_stream(SimpleNamespace(stream="stdout", text="[3/4] almost there"))
        out = self._output_dir / "fake_api_out.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"fake api output")
        cancelled = mode == "cancelled"
        self._result = SimpleNamespace(
            success=mode == "ok" or mode == "artifacts",
            generated_files=[] if mode in ("fail", "artifacts", "cancelled") else [str(out)],
            errors=[SimpleNamespace(message="fake API boom")] if mode == "fail" else [],
            cancelled=cancelled,
            artifacts=(SimpleNamespace(path=str(out)),) if mode == "artifacts" else (),
        )
        self._done.set()
    def _run(self):
        mode = self._behavior.get("mode", "ok")
        delay = float(self._behavior.get("delay", 0.2))
        start = time.monotonic()
        while not self._cancelled.is_set():
            if mode != "hang" and time.monotonic() - start >= delay:
                self._finish(mode)
                return
            time.sleep(0.05)
        self._finish("cancelled")

class FakeSession:
    def __init__(self, root, output_dir, callbacks, behavior):
        self._root, self._output_dir, self._callbacks, self._behavior = root, output_dir, callbacks, behavior
    def get_default_settings(self, model_type):
        return {}
    def submit_task(self, settings, callbacks=None):
        return FakeJob(settings, callbacks or self._callbacks, self._behavior, self._output_dir)

def init(*, root=None, output_dir=None, callbacks=None, cli_args=(), console_output=True):
    tuple(str(a) for a in cli_args)  # real WanGPSession does this: None crashes
    return FakeSession(root, output_dir, callbacks, _behavior(root))
'''


def _job():
    return {"id": "a" * 32, "mode": "text_to_video", "prompt": "a cat on the moon",
            "negative_prompt": "", "model_type": "ltx2_25_22B_distilled",
            "resolution": "640x360", "video_length": 17,
            "num_inference_steps": 8, "seed": -1, "settings": {}}


def _run_api(monkeypatch, tmp_path, behavior, is_cancelled=lambda: False, timeout=0):
    root = tmp_path / "wan"
    (root / "shared").mkdir(parents=True)
    (root / "wgp.py").write_text("# dummy\n")
    (root / "shared" / "__init__.py").write_text("")
    (root / "shared" / "api.py").write_text(FAKE_API)
    (root / "fake_behavior.json").write_text(json.dumps(behavior))
    for name in [n for n in sys.modules if n == "shared" or n.startswith("shared.")]:
        del sys.modules[name]
    monkeypatch.setattr(config, "WANGP_ROOT", root)
    monkeypatch.setattr(config, "WANGP_CLI_ARGS", [])
    monkeypatch.setattr(config, "WANGP_TIMEOUT_SECONDS", timeout)
    stages = []
    t0 = time.monotonic()
    try:
        outputs = ApiPipeline().run(_job(), [], tmp_path / "out",
                                     lambda p, s: stages.append(s), is_cancelled)
        return outputs, stages, time.monotonic() - t0, None
    except Exception as e:  # noqa: BLE001 - returned for assertions
        return None, stages, time.monotonic() - t0, e


def test_api_success_progress_and_streammessage(monkeypatch, tmp_path):
    outputs, stages, _, err = _run_api(monkeypatch, tmp_path, {"mode": "ok", "delay": 0.3})
    assert err is None, err
    assert [p.name for p in outputs] == ["fake_api_out.mp4"]
    assert any("[2/4]" in s for s in stages)   # ProgressUpdate current/total
    assert any("[3/4]" in s for s in stages)   # StreamMessage.text parsed, no crash


def test_api_error_details_surface(monkeypatch, tmp_path):
    _, _, _, err = _run_api(monkeypatch, tmp_path, {"mode": "fail", "delay": 0.2})
    assert isinstance(err, PipelineError) and "fake API boom" in str(err)


def test_api_outputs_fall_back_to_artifacts(monkeypatch, tmp_path):
    outputs, _, _, err = _run_api(monkeypatch, tmp_path, {"mode": "artifacts", "delay": 0.2})
    assert err is None, err
    assert [p.name for p in outputs] == ["fake_api_out.mp4"]


def test_api_timeout(monkeypatch, tmp_path):
    _, _, elapsed, err = _run_api(monkeypatch, tmp_path, {"mode": "hang"}, timeout=2)
    assert isinstance(err, PipelineError) and "timed out after 2s" in str(err)
    assert elapsed < 10


def test_api_cancel(monkeypatch, tmp_path):
    t0 = time.monotonic()
    _, _, elapsed, err = _run_api(
        monkeypatch, tmp_path, {"mode": "hang"},
        is_cancelled=lambda: time.monotonic() - t0 > 1)
    assert isinstance(err, Cancelled)
    assert elapsed < 10
