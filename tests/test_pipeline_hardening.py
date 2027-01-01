"""Pipeline hardening tests (no GPU, no network):

- CliPipeline: a WanGP that hangs silently must still hit the timeout and
  respond to cancel (stdout is read on a thread), and failures must carry
  WanGP's last output lines in the error the user sees.
- ColabPipeline: transient bridge poll failures are retried (the GPU job is
  still running remotely); only repeated failures fail the job.
"""

import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest  # noqa: E402
from app import config  # noqa: E402
from app.pipeline import (  # noqa: E402
    ApiPipeline,
    Cancelled,
    CliPipeline,
    ColabPipeline,
    PipelineError,
    TelaPipeline,
    _run_bounded,
    build_settings,
    validate_settings_with_wangp,
)


def _job():
    return {
        "id": "a" * 32,
        "mode": "text_to_video",
        "prompt": "a cat on the moon",
        "negative_prompt": "",
        "model_type": "ltx2_25_22B_distilled",
        "resolution": "640x360",
        "video_length": 17,
        "num_inference_steps": 8,
        "seed": -1,
        "settings": {},
    }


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
        CliPipeline().run(
            _job(), [], out, lambda p, s: None, lambda: time.monotonic() - t0 > 1
        )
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

    def fake_download(path, dest, is_cancelled, timeout=300):
        Path(dest).write_bytes(b"fake-output-bytes")

    pipe._download = fake_download
    return pipe, calls


def test_colab_poll_tolerates_transient_blips(monkeypatch, tmp_path):
    pipe, calls = _colab_pipe(
        monkeypatch,
        [
            PipelineError("tunnel blip"),
            PipelineError("tunnel blip again"),
            {"status": "succeeded", "progress": 100, "outputs": ["out.mp4"]},
        ],
    )
    stages = []
    outputs = pipe.run(
        _job(), [], tmp_path / "out", lambda p, s: stages.append(s), lambda: False
    )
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


# --------------------------------------------------------------------------- #
# build_settings coercion: garbage job fields degrade to defaults/clamps,
# never a raw ValueError/TypeError from int() deep in the adapter.
# --------------------------------------------------------------------------- #
def test_build_settings_tolerates_garbage_numbers():
    job = _job()
    job.update(
        {
            "video_length": "abc",
            "num_inference_steps": "12",
            "seed": "7",
            "prompt": None,
            "negative_prompt": 123,
            "model_type": None,
            "resolution": None,
        }
    )
    s = build_settings(job, [])
    assert s["video_length"] == 81
    assert s["num_inference_steps"] == 12
    assert s["seed"] == 7
    assert s["prompt"] == "" and s["negative_prompt"] == "123"
    assert s["model_type"] == "" and s["resolution"] == "832x480"

    job2 = _job()
    job2.update({"video_length": -5, "seed": "x", "num_inference_steps": True})
    s2 = build_settings(job2, [])
    assert s2["video_length"] == 1 and s2["seed"] == -1
    assert s2["num_inference_steps"] == 30  # bool is garbage -> default

    job3 = _job()
    job3.update({"video_length": 10**9, "num_inference_steps": 10**9})
    s3 = build_settings(job3, [])
    assert s3["video_length"] == 100_000 and s3["num_inference_steps"] == 10_000


def test_build_settings_accepts_str_paths():
    s = build_settings(_job(), ["frame.png", "clip.mp4"])
    job = dict(_job(), mode="image_to_video")
    s = build_settings(job, ["frame.png"])
    assert s["image_start"] == "frame.png"


# --------------------------------------------------------------------------- #
# validate_settings_with_wangp: bounded subprocess runs. A hanging torch
# probe or dry-run must come back as a structured failure dict (not a raw
# TimeoutExpired), and a flooding child must not grow memory without bound.
# --------------------------------------------------------------------------- #
def _fake_python(tmp_path, body: str) -> Path:
    py = tmp_path / "fake_python"
    py.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    py.chmod(0o755)
    return py


def _validate_env(monkeypatch, tmp_path, fake: Path):
    root = tmp_path / "wan"
    root.mkdir(parents=True, exist_ok=True)
    (root / "wgp.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(config, "WANGP_ROOT", root)
    monkeypatch.setattr(config, "WANGP_DRYRUN_PYTHON", str(fake))
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "outputs")


def test_validate_probe_hang_returns_structured_failure(monkeypatch, tmp_path):
    _validate_env(
        monkeypatch, tmp_path, _fake_python(tmp_path, "import time\ntime.sleep(60)\n")
    )
    monkeypatch.setattr(config, "WANGP_VALIDATE_PROBE_TIMEOUT_SECONDS", 1)
    t0 = time.monotonic()
    result = validate_settings_with_wangp(_job(), [])
    assert time.monotonic() - t0 < 10
    assert result["ok"] is False and result["returncode"] == -1
    assert "timed out" in result["output"]


def test_validate_dryrun_timeout_is_structured(monkeypatch, tmp_path):
    body = (
        "import sys, time\n"
        "if '-c' in sys.argv:\n    sys.exit(0)\n"
        "time.sleep(60)\n"
    )
    _validate_env(monkeypatch, tmp_path, _fake_python(tmp_path, body))
    monkeypatch.setattr(config, "WANGP_VALIDATE_TIMEOUT_SECONDS", 1)
    t0 = time.monotonic()
    result = validate_settings_with_wangp(_job(), [])
    assert time.monotonic() - t0 < 10
    assert result["ok"] is False and result["returncode"] == -1
    assert "timed out" in result["output"]


def test_validate_dryrun_output_is_bounded(monkeypatch, tmp_path):
    body = (
        "import sys\n"
        "if '-c' in sys.argv:\n    sys.exit(0)\n"
        "for _ in range(60000):\n    print('x' * 100)\n"
        "print('[OK] settings valid')\n"
    )
    _validate_env(monkeypatch, tmp_path, _fake_python(tmp_path, body))
    monkeypatch.setattr(config, "WANGP_VALIDATE_TIMEOUT_SECONDS", 60)
    result = validate_settings_with_wangp(_job(), [])
    assert result["valid"] is True
    assert "[OK]" in result["output"]
    assert len(result["output"]) <= 4000  # tail only, never the whole flood


def test_validate_missing_python_is_structured_failure(monkeypatch, tmp_path):
    root = tmp_path / "wan"
    root.mkdir(parents=True, exist_ok=True)
    (root / "wgp.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(config, "WANGP_ROOT", root)
    monkeypatch.setattr(config, "WANGP_DRYRUN_PYTHON", "/nonexistent/wangp-python-xyz")
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "outputs")
    result = validate_settings_with_wangp(_job(), [])
    assert result["ok"] is False and result["returncode"] == -1
    assert "Cannot run Python" in result["detail"]


def test_run_bounded_missing_command_raises_oserror(tmp_path):
    with pytest.raises(OSError):
        _run_bounded(["/nonexistent/wangp-python-xyz", "-c", "pass"], timeout=5)


# --------------------------------------------------------------------------- #
# ApiPipeline: fake WanGP shared.api module. submit_task failures become
# PipelineError; garbage callback progress must not crash the run.
# --------------------------------------------------------------------------- #
def _fake_wan_root(tmp_path, api_py: str) -> Path:
    root = tmp_path / "wanapi"
    (root / "shared").mkdir(parents=True)
    (root / "wgp.py").write_text("", encoding="utf-8")
    (root / "shared" / "__init__.py").write_text("", encoding="utf-8")
    (root / "shared" / "api.py").write_text(api_py, encoding="utf-8")
    return root


def _run_api(monkeypatch, tmp_path, api_py: str):
    root = _fake_wan_root(tmp_path, api_py)
    monkeypatch.setattr(config, "WANGP_ROOT", root)
    for mod in ("shared", "shared.api"):
        sys.modules.pop(mod, None)
    try:
        return ApiPipeline().run(
            _job(), [], tmp_path / "out", lambda p, s: None, lambda: False
        )
    finally:
        for mod in ("shared", "shared.api"):
            sys.modules.pop(mod, None)
        if str(root) in sys.path:
            sys.path.remove(str(root))


_API_SUBMIT_BOOM = """
class _Job:
    def result(self, timeout=None):
        raise AssertionError("result must not be reached")


class _Session:
    def get_default_settings(self, model_type):
        return {}

    def submit_task(self, settings, callbacks=None):
        raise RuntimeError("boom-submit")


def init(root=None, output_dir=None, callbacks=None, cli_args=None, console_output=True):
    return _Session()
"""


def test_api_submit_task_failure_is_pipeline_error(monkeypatch, tmp_path):
    with pytest.raises(PipelineError) as ei:
        _run_api(monkeypatch, tmp_path, _API_SUBMIT_BOOM)
    assert "submit_task" in str(ei.value) and "boom-submit" in str(ei.value)


_API_GARBAGE_PROGRESS = """
import types
from pathlib import Path


class _Job:
    def __init__(self, out_file):
        self._out = out_file

    def result(self, timeout=None):
        return types.SimpleNamespace(success=True, generated_files=[str(self._out)], errors=[])


class _Session:
    def __init__(self, output_dir):
        self._output_dir = Path(output_dir)

    def get_default_settings(self, model_type):
        return {}

    def submit_task(self, settings, callbacks=None):
        out = self._output_dir / "gen.mp4"
        out.write_bytes(b"video")
        update = types.SimpleNamespace(progress="bogus", status="working",
                                       current_step="x", total_steps="y")
        callbacks.on_progress(update)
        callbacks.on_status("starting")
        callbacks.on_stream("noise [not-a-step]")
        return _Job(out)


def init(root=None, output_dir=None, callbacks=None, cli_args=None, console_output=True):
    return _Session(output_dir)
"""


def test_api_garbage_callback_progress_does_not_crash(monkeypatch, tmp_path):
    outputs = _run_api(monkeypatch, tmp_path, _API_GARBAGE_PROGRESS)
    assert [p.name for p in outputs] == ["gen.mp4"]


# --------------------------------------------------------------------------- #
# Spawn failures (bad interpreter/binary) surface as PipelineError.
# --------------------------------------------------------------------------- #
def test_cli_missing_python_is_pipeline_error(cli_out, monkeypatch):
    out = cli_out("print('hi')\n")
    monkeypatch.setattr(config, "WANGP_PYTHON", "/nonexistent/wangp-python-xyz")
    with pytest.raises(PipelineError) as ei:
        CliPipeline().run(_job(), [], out, lambda p, s: None, lambda: False)
    assert "Cannot start WanGP" in str(ei.value)


def test_tela_nonexecutable_binary_is_pipeline_error(monkeypatch, tmp_path):
    diffusion = tmp_path / "models" / "diffusion_models"
    diffusion.mkdir(parents=True)
    (diffusion / "minimax_h3_fl2va_pruned.safetensors").write_bytes(b"x")
    fake_bin = tmp_path / "tela"
    fake_bin.write_text("not a binary\n", encoding="utf-8")  # no exec bit
    monkeypatch.setattr(config, "TELA_BIN", str(fake_bin))
    monkeypatch.setattr(config, "TELA_MODELS_DIR", str(tmp_path / "models"))
    job = _job()
    job["model_type"] = "minimax_h3_fl2va_pruned"
    with pytest.raises(PipelineError) as ei:
        TelaPipeline().run(job, [], tmp_path / "out", lambda p, s: None, lambda: False)
    assert "Cannot start tela" in str(ei.value)


# --------------------------------------------------------------------------- #
# ColabPipeline transport bounds: capped _request reads, streamed cancel-
# aware _download, local input-size pre-check, multipart header hygiene.
# --------------------------------------------------------------------------- #
def test_colab_request_rejects_oversized_response(monkeypatch):
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"x" * 100_000
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(
            config, "WANGP_COLAB_URL", f"http://127.0.0.1:{server.server_address[1]}"
        )
        monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", "")
        pipe = ColabPipeline()
        with pytest.raises(PipelineError) as ei:
            pipe._request("GET", "/bridge/health", limit=1000)
        assert "too large" in str(ei.value)
        assert len(pipe._request("GET", "/bridge/health")) == 100_000
    finally:
        server.shutdown()
        server.server_close()


def _fake_urlopen(chunks):
    class FakeResp:
        def __init__(self):
            self._chunks = list(chunks)

        def read(self, n=-1):
            return self._chunks.pop(0) if self._chunks else b""

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    return lambda req, timeout=None: FakeResp()


def test_colab_download_streams_bytes(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WANGP_COLAB_URL", "http://bridge.test")
    monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", "")
    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen([b"ab", b"cd"]))
    dest = tmp_path / "out.mp4"
    ColabPipeline()._download("/bridge/jobs/j/outputs/out.mp4", dest, lambda: False)
    assert dest.read_bytes() == b"abcd"


def test_colab_download_cancel_removes_partial(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WANGP_COLAB_URL", "http://bridge.test")
    monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", "")
    monkeypatch.setattr(
        "urllib.request.urlopen", _fake_urlopen([b"chunk1", b"chunk2", b"chunk3"])
    )
    calls = {"n": 0}

    def is_cancelled():
        calls["n"] += 1
        return calls["n"] > 1  # allow the first chunk, cancel on the next

    dest = tmp_path / "out.mp4"
    with pytest.raises(Cancelled):
        ColabPipeline()._download("/bridge/jobs/j/outputs/out.mp4", dest, is_cancelled)
    assert not dest.exists()


def test_colab_inputs_over_cap_fail_before_submit(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WANGP_COLAB_URL", "http://bridge.test")
    monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", "")
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 1)
    big = tmp_path / "big.mp4"
    big.write_bytes(b"x" * (2 * 1024 * 1024))
    with pytest.raises(PipelineError) as ei:
        ColabPipeline().run(
            _job(), [big], tmp_path / "out", lambda p, s: None, lambda: False
        )
    assert "inputs total" in str(ei.value)


def test_colab_multipart_sanitizes_filename_crlf(tmp_path):
    f = tmp_path / "a\r\nb.png"
    f.write_bytes(b"png")
    body, _ctype = ColabPipeline._multipart("{}", [f])
    assert b'filename="a__b.png"' in body
    assert b"a\r\nb.png" not in body


def _ffmpeg_or_skip():
    imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
    return imageio_ffmpeg.get_ffmpeg_exe()


def _tiny_video_and_tone(tmp_path, video_secs=2.0, audio_secs=0.5):
    import subprocess

    exe = _ffmpeg_or_skip()
    video = tmp_path / "video.mp4"
    subprocess.run(
        [
            exe,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=red:s=160x90:d={video_secs}:r=12",
            "-pix_fmt",
            "yuv420p",
            str(video),
        ],
        check=True,
        capture_output=True,
    )
    audio = tmp_path / "song.wav"
    subprocess.run(
        [
            exe,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:d={audio_secs}",
            str(audio),
        ],
        check=True,
        capture_output=True,
    )
    return exe, video, audio


def _probe_streams(exe, path):
    import subprocess

    r = subprocess.run([exe, "-i", str(path)], capture_output=True, text=True)
    return r.stderr


def test_mix_soundtrack_mixes_in_place_keeping_the_name(tmp_path):
    from app.pipeline import mix_soundtrack

    exe, video, audio = _tiny_video_and_tone(tmp_path)
    stages = []
    out = mix_soundtrack([audio], [video], lambda pct, stage: stages.append(stage))
    # same path/name back, video stream intact, audio stream added, no temp left
    assert out == [video] and video.name == "video.mp4" and video.is_file()
    err = _probe_streams(exe, video)
    assert "Video:" in err and "Audio:" in err
    # the 0.5s tone was padded to the 2s video, not the other way round
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", err)
    assert (
        m
        and abs(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) - 2.0)
        < 0.6
    )
    assert not list(tmp_path.glob("*.soundtrack.mp4"))
    assert "Mixing soundtrack" in stages


def test_mix_soundtrack_leaves_outputs_untouched_without_usable_audio(tmp_path):
    from app.pipeline import mix_soundtrack

    _, video, _audio = _tiny_video_and_tone(tmp_path)
    before = video.read_bytes()
    fake = tmp_path / "song.mp3"
    fake.write_bytes(b"not audio at all")
    # corrupt audio: silent video stays exactly as generated, no temp litter
    assert mix_soundtrack([fake], [video]) == [video]
    assert video.read_bytes() == before
    # no audio input at all: untouched too
    assert mix_soundtrack([], [video]) == [video]
    assert video.read_bytes() == before
    assert not list(tmp_path.glob("*.soundtrack.mp4"))


def test_mix_soundtrack_reports_a_dropped_soundtrack(tmp_path):
    # Best-effort stays (the video is still delivered), but a silently dropped
    # attached soundtrack must be reported through `notes`, not swallowed.
    from app.pipeline import mix_soundtrack

    _, video, _audio = _tiny_video_and_tone(tmp_path)
    fake = tmp_path / "song.mp3"
    fake.write_bytes(b"not audio at all")
    notes: list[str] = []
    assert mix_soundtrack([fake], [video], None, notes) == [video]
    assert notes and notes[0].startswith("soundtrack not mixed")

    # No audio attached is normal, not a problem: no note.
    clean: list[str] = []
    mix_soundtrack([], [video], None, clean)
    assert clean == []


def test_colab_error_snippet_is_read_bounded(monkeypatch):
    # the bridge error detail must be read with a cap, not read-all-then-slice:
    # a bridge erroring with a huge body must not be slurped into memory
    import io
    import urllib.error

    monkeypatch.setattr(config, "WANGP_COLAB_URL", "http://bridge.test")
    monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", "")

    def _raise(req, timeout=None):
        raise urllib.error.HTTPError(
            req.full_url, 500, "boom", {}, io.BytesIO(b"x" * 100_000)
        )

    monkeypatch.setattr("urllib.request.urlopen", _raise)
    with pytest.raises(PipelineError) as ei:
        ColabPipeline()._request("GET", "/bridge/health")
    assert "x" * 300 in str(ei.value)
    assert str(ei.value).count("x") == 300  # snippet capped, body not consumed whole


def test_ffmpeg_inputs_are_pinned_to_a_local_container():
    """A media upload is data, not a URL and not "whatever parses".

    Probing ffmpeg follows whatever the bytes say: an upload named clip.mp4 that
    is really an HLS playlist makes it fetch the URLs inside (SSRF from the
    studio's network position) and retry for a minute. So the demuxer is pinned
    from the suffix — no probing — and only local protocols are allowed.
    """
    from app.pipeline import PipelineError, _ffmpeg_input

    args = _ffmpeg_input("/tmp/clip.mp4")
    assert "-nostdin" in args  # never reads the server's stdin
    assert args[args.index("-protocol_whitelist") + 1] == "file,pipe,crypto,data"
    allowed = args[args.index("-protocol_whitelist") + 1].split(",")
    for network in ("http", "https", "tcp", "udp", "rtp", "rtmp", "srt", "ftp"):
        assert network not in allowed
    # the container is chosen by suffix, not guessed by the demuxer
    assert args[args.index("-f") + 1] == "mov"
    assert _ffmpeg_input("/tmp/a.mkv")[-1] == "/tmp/a.mkv"
    assert "matroska,webm" in _ffmpeg_input("/tmp/a.mkv")
    assert "webp_pipe" in _ffmpeg_input("/tmp/a.webp")
    # seeking stays an INPUT option (before -i) so it is fast and frame-exact
    seek = _ffmpeg_input("/tmp/clip.mp4", fast_seek=1.5)
    assert seek.index("-ss") < seek.index("-i") and "1.500" in seek
    # an unknown container is refused instead of handed to a probing demuxer
    with pytest.raises(PipelineError):
        _ffmpeg_input("/tmp/clip.m3u8")


def test_a_playlist_named_mp4_cannot_make_ffmpeg_fetch(tmp_path):
    """The suffix decides: HLS bytes in a .mp4 never reach the HLS demuxer."""
    import subprocess

    exe = _ffmpeg_or_skip()
    from app.pipeline import _ffmpeg_input

    playlist = tmp_path / "clip.mp4"  # the extension the upload route accepts
    playlist.write_text(
        "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nhttp://127.0.0.1:9/secret.ts\n",
        encoding="utf-8",
    )
    r = subprocess.run(
        [exe, *_ffmpeg_input(playlist), "-frames:v", "1", str(tmp_path / "out.png")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode != 0
    assert not (tmp_path / "out.png").exists()
    # it failed as bad data, without even trying the URL (no retry loop, no
    # connection attempt to the segment host)
    assert "127.0.0.1" not in (r.stderr or "")
    assert "invalid data" in (r.stderr or "").lower()
