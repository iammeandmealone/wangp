"""Pipeline hardening tests (no GPU, no network):

- CliPipeline: a WanGP that hangs silently must still hit the timeout and
  respond to cancel (stdout is read on a thread), and failures must carry
  WanGP's last output lines in the error the user sees.
- ColabPipeline: transient bridge poll failures are retried (the GPU job is
  still running remotely); only repeated failures fail the job.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest  # noqa: E402
from app import config  # noqa: E402
from app.pipeline import Cancelled, CliPipeline, ColabPipeline, PipelineError  # noqa: E402


def _job():
    return {"id": "a" * 32, "mode": "text_to_video", "prompt": "a cat on the moon",
            "negative_prompt": "", "model_type": "ltx2_25_22B_distilled",
            "resolution": "640x360", "video_length": 17,
            "num_inference_steps": 8, "seed": -1, "settings": {}}


@pytest.fixture
def cli_out(monkeypatch, tmp_path):
    """Point CliPipeline at a fake WanGP checkout; returns the output dir."""
    def setup(script: str, timeout: int = 0):
        root = tmp_path / "wan"
        root.mkdir(parents=True, exist_ok=True)
        (root / "wgp.py").write_text(script, encoding="utf-8")
        monkeypatch.setattr(config, "WANGP_ROOT", root)
        monkeypatch.setattr(config, "WANGP_PYTHON", sys.executable)
        monkeypatch.setattr(config, "WANGP_TIMEOUT_SECONDS", timeout)
        monkeypatch.setattr(config, "WANGP_CLI_ARGS", [])
        return tmp_path / "out"
    return setup


def test_cli_error_includes_wan_output_tail(cli_out):
    out = cli_out(
        'print("[1/4] loading fake model", flush=True)\n'
        'print("ERROR: synthetic boom", flush=True)\n'
        "raise SystemExit(3)\n"
    )
    with pytest.raises(PipelineError) as ei:
        CliPipeline().run(_job(), [], out, lambda p, s: None, lambda: False)
    msg = str(ei.value)
    assert "code 3" in msg and "synthetic boom" in msg


def test_cli_timeout_kills_silent_process(cli_out):
    out = cli_out(
        'print("starting then hanging silently", flush=True)\n'
        "import time; time.sleep(30)\n",
        timeout=2,
    )
    t0 = time.monotonic()
    with pytest.raises(PipelineError) as ei:
        CliPipeline().run(_job(), [], out, lambda p, s: None, lambda: False)
    assert time.monotonic() - t0 < 10  # did not wait for the 30s sleep
    msg = str(ei.value)
    assert "timed out after 2s" in msg and "starting then hanging" in msg


def test_cli_cancel_works_when_silent(cli_out):
    out = cli_out(
        'print("starting then hanging silently", flush=True)\n'
        "import time; time.sleep(30)\n"
    )
    t0 = time.monotonic()
    with pytest.raises(Cancelled):
        CliPipeline().run(_job(), [], out, lambda p, s: None,
                          lambda: time.monotonic() - t0 > 1)
    assert time.monotonic() - t0 < 10


def _colab_pipe(monkeypatch, poll_effects):
    monkeypatch.setattr(config, "WANGP_COLAB_URL", "http://bridge.test")
    monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", "")
    monkeypatch.setattr(config, "WANGP_COLAB_POLL_SECONDS", 0.01)
    monkeypatch.setattr(config, "WANGP_TIMEOUT_SECONDS", 0)
    pipe = ColabPipeline()
    calls = {"polls": 0}
    effects = list(poll_effects)

    def fake_json(method, path, body=None, content_type=None, timeout=30):
        if path == "/bridge/health":
            return {"wan_found": True}
        if method == "POST":
            return {"job_id": "bridge-1"}
        calls["polls"] += 1
        effect = effects.pop(0)
        if isinstance(effect, Exception):
            raise effect
        return effect

    pipe._json = fake_json
    pipe._request = lambda *a, **k: b"fake-output-bytes"
    return pipe, calls


def test_colab_poll_tolerates_transient_blips(monkeypatch, tmp_path):
    pipe, calls = _colab_pipe(monkeypatch, [
        PipelineError("tunnel blip"), PipelineError("tunnel blip again"),
        {"status": "succeeded", "progress": 100, "outputs": ["out.mp4"]},
    ])
    stages = []
    outputs = pipe.run(_job(), [], tmp_path / "out",
                       lambda p, s: stages.append(s), lambda: False)
    assert [p.name for p in outputs] == ["out.mp4"]
    assert (tmp_path / "out" / "out.mp4").read_bytes() == b"fake-output-bytes"
    assert calls["polls"] == 3
    assert any("retrying (1/6)" in s for s in stages)


def test_colab_poll_gives_up_after_repeated_failures(monkeypatch, tmp_path):
    pipe, calls = _colab_pipe(monkeypatch, [PipelineError("bridge down")] * 10)
    with pytest.raises(PipelineError) as ei:
        pipe.run(_job(), [], tmp_path / "out", lambda p, s: None, lambda: False)
    assert "Lost connection" in str(ei.value) and "bridge-1" in str(ei.value)
    assert calls["polls"] == 6
