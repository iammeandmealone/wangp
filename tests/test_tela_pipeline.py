"""TelaPipeline tests — a stub `tela` executable (like the stub wgp.py in
test_colab_pipeline.py) records its argv, writes a fake output, and can fail
or sleep on cue. No real tela binary / GPU / checkpoints are needed, and no
generation is claimed: this covers the adapter contract from docs/TELA.md
(argv mapping, checkpoint resolution, cancel/timeout plumbing, mode wiring).
"""

import json
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app.config as config  # noqa: E402
from app import credentials  # noqa: E402
from app.main import app  # noqa: E402
from app.pipeline import (  # noqa: E402
    Cancelled,
    PipelineError,
    TelaPipeline,
    _tela_checkpoint,
    build_tela_command,
    get_pipeline,
    tela_info,
)

STUB_TELA = """\
import json, os, sys, time
from pathlib import Path

argv = sys.argv[1:]
log = os.environ.get("TELA_STUB_LOG")
if log:
    Path(log).write_text(json.dumps(argv), encoding="utf-8")
prompt = argv[argv.index("--prompt") + 1] if "--prompt" in argv else ""
print("[1/2] rendering", flush=True)
if "FAILTEST" in prompt:
    print("stub tela boom", flush=True)
    raise SystemExit(3)
if "SLEEPTEST" in prompt:
    time.sleep(30)
out = Path(argv[argv.index("-o") + 1])
out.parent.mkdir(parents=True, exist_ok=True)
out.write_bytes(b"stub-tela-output prompt=" + prompt.encode())
print("[2/2] done", flush=True)
"""

FL2VA_FILE = "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
REF2VA_FILE = "minimax_h3_ref2va_pruned_int8_convrot.safetensors"


def _stub_tela(tmp_path: Path) -> Path:
    stub = tmp_path / "tela"
    stub.write_text(f"#!{sys.executable}\n" + STUB_TELA, encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    return stub


def _models_dir(tmp_path: Path, names=(FL2VA_FILE, REF2VA_FILE)) -> Path:
    diffusion = tmp_path / "models" / "diffusion_models"
    diffusion.mkdir(parents=True)
    for name in names:
        (diffusion / name).write_bytes(b"fake-weights")
    return tmp_path / "models"


def _configure(
    monkeypatch, tmp_path, *, stub=True, checkpoint_files=(FL2VA_FILE, REF2VA_FILE)
):
    bin_path = _stub_tela(tmp_path) if stub else tmp_path / "no-such-tela"
    monkeypatch.setattr(config, "TELA_BIN", str(bin_path))
    monkeypatch.setattr(
        config, "TELA_MODELS_DIR", _models_dir(tmp_path, checkpoint_files)
    )
    monkeypatch.setattr(config, "TELA_VRAM_BUDGET", "")
    monkeypatch.setattr(config, "TELA_CHECKPOINT_FL2VA", "")
    monkeypatch.setattr(config, "TELA_CHECKPOINT_REF2VA", "")
    monkeypatch.setenv("TELA_STUB_LOG", str(tmp_path / "argv.json"))
    return bin_path


def _job(**over):
    job = {
        "id": "a" * 32,
        "mode": "text_to_video",
        "prompt": "a cat walking, slow push-in",
        "negative_prompt": "",
        "model_type": "minimax_h3_fl2va_pruned",
        "resolution": "736x1280",
        "video_length": 124,
        "num_inference_steps": 30,
        "seed": -1,
        "settings": {},
    }
    job.update(over)
    return job


def _argv(tmp_path: Path) -> list:
    return json.loads((tmp_path / "argv.json").read_text(encoding="utf-8"))


def _flag_value(argv: list, flag: str):
    return argv[argv.index(flag) + 1] if flag in argv else None


# --------------------------------------------------------------------------- #
# Pure argv mapping
# --------------------------------------------------------------------------- #
def test_build_tela_command_fl2va_text_image_and_seed(tmp_path):
    ckpt = tmp_path / FL2VA_FILE
    out = tmp_path / "tela_output.mp4"
    argv = build_tela_command(_job(), [], ckpt, out, binary="tela")
    assert argv[:2] == ["tela", "render"]
    assert _flag_value(argv, "--checkpoint") == str(ckpt)
    assert _flag_value(argv, "--size") == "736x1280"
    assert _flag_value(argv, "--frames") == "124"
    assert "--seed" not in argv  # seed -1 = random: flag omitted
    assert _flag_value(argv, "--audio") == "generate"
    assert argv[-2:] == ["-o", str(out)]

    argv = build_tela_command(
        _job(seed=42, settings={"tela_vram_budget": "3GB"}),
        [],
        ckpt,
        out,
        binary="tela",
    )
    assert _flag_value(argv, "--seed") == "42"
    assert _flag_value(argv, "--vram-budget") == "3GB"

    first, last = tmp_path / "start.png", tmp_path / "end.png"
    argv = build_tela_command(
        _job(mode="image_to_video"), [first, last], ckpt, out, binary="tela"
    )
    assert _flag_value(argv, "--first-frame") == str(first)
    assert _flag_value(argv, "--last-frame") == str(last)


def test_build_tela_command_ref2va_recreate(tmp_path):
    ckpt = tmp_path / REF2VA_FILE
    out = tmp_path / "tela_output.mp4"
    guide, sheet = tmp_path / "guide.mp4", tmp_path / "sheet.png"
    job = _job(mode="video_recreate", model_type="minimax_h3_ref2va_pruned")
    argv = build_tela_command(job, [guide, sheet], ckpt, out, binary="tela")
    refs = [argv[i + 1] for i, a in enumerate(argv) if a == "--ref"]
    assert refs == [str(guide), str(sheet)]
    assert _flag_value(argv, "--audio") == "forced"  # guide video present
    assert "--first-frame" not in argv

    # the WanGP control model id routes to the same Ref2VA shape
    job2 = _job(mode="video_recreate", model_type="minimax_h3_control_pruned")
    argv2 = build_tela_command(job2, [guide], ckpt, out, binary="tela")
    assert _flag_value(argv2, "--ref") == str(guide)


def test_build_tela_command_unknown_model_generic_dispatch(tmp_path):
    """Non-MiniMax model_types are accepted (no model gate): dispatch is
    generic by mode — first/last-frame for image_to_video, --ref for
    video_recreate, plain audio-generate otherwise."""
    ckpt = tmp_path / "some_other_model.safetensors"

    cmd = build_tela_command(
        _job(model_type="ltx2_25_22B_distilled"), [], ckpt, tmp_path / "o.mp4"
    )
    assert _flag_value(cmd, "--checkpoint") == str(ckpt)
    assert _flag_value(cmd, "--audio") == "generate"
    assert "--first-frame" not in cmd and "--ref" not in cmd

    img1, img2 = tmp_path / "a.png", tmp_path / "b.png"
    cmd = build_tela_command(
        _job(model_type="some_model", mode="image_to_video"),
        [img1, img2],
        ckpt,
        tmp_path / "o.mp4",
    )
    assert _flag_value(cmd, "--first-frame") == str(img1)
    assert _flag_value(cmd, "--last-frame") == str(img2)
    assert _flag_value(cmd, "--audio") == "generate"

    vid, ref_img = tmp_path / "guide.mp4", tmp_path / "ref.png"
    cmd = build_tela_command(
        _job(model_type="some_model", mode="video_recreate"),
        [vid, ref_img],
        ckpt,
        tmp_path / "o.mp4",
    )
    refs = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--ref"]
    assert refs == [str(vid), str(ref_img)]
    assert _flag_value(cmd, "--audio") == "forced"


# --------------------------------------------------------------------------- #
# End to end against the stub binary
# --------------------------------------------------------------------------- #
def test_tela_pipeline_runs_stub_end_to_end(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    progress: list[tuple[int, str]] = []
    start_img = tmp_path / "start.png"
    start_img.write_bytes(b"fake-png")
    job = _job(mode="image_to_video", seed=7)
    outputs = TelaPipeline().run(
        job,
        [start_img],
        tmp_path / "out",
        lambda p, s: progress.append((p, s)),
        lambda: False,
    )
    assert [o.name for o in outputs] == ["tela_output.mp4"]
    assert outputs[0].read_bytes().startswith(b"stub-tela-output prompt=a cat walking")
    assert progress[-1][0] == 100

    argv = _argv(tmp_path)
    assert argv[0] == "render"
    assert _flag_value(argv, "--checkpoint").endswith(FL2VA_FILE)
    assert _flag_value(argv, "--first-frame") == str(start_img)
    assert _flag_value(argv, "--seed") == "7"
    assert _flag_value(argv, "--size") == "736x1280"


def test_tela_pipeline_unknown_model_runs_with_checkpoint(monkeypatch, tmp_path):
    """Any model_type may use tela mode now: a `<model>*.safetensors` file in
    diffusion_models resolves exactly like the H3 families' checkpoints do."""
    _configure(
        monkeypatch,
        tmp_path,
        checkpoint_files=("some_other_model_weights.safetensors",),
    )
    outputs = TelaPipeline().run(
        _job(model_type="some_other_model"),
        [],
        tmp_path / "out",
        lambda p, s: None,
        lambda: False,
    )
    assert [o.name for o in outputs] == ["tela_output.mp4"]
    argv = _argv(tmp_path)
    assert _flag_value(argv, "--checkpoint").endswith(
        "some_other_model_weights.safetensors"
    )


def test_tela_pipeline_unknown_model_without_checkpoint_fails_clearly(
    monkeypatch, tmp_path
):
    _configure(monkeypatch, tmp_path, checkpoint_files=())
    with pytest.raises(PipelineError, match="no tela checkpoint") as ei:
        TelaPipeline().run(
            _job(model_type="vace_14B"),
            [],
            tmp_path / "out",
            lambda p, s: None,
            lambda: False,
        )
    # guidance, not a model gate: upstream tela ships only H3 weights, so the
    # fix is an explicit checkpoint — the error says exactly that
    assert "tela_checkpoint" in str(ei.value)
    assert "only supports" not in str(ei.value)
    assert not (tmp_path / "argv.json").exists()  # stub never invoked


def test_tela_checkpoint_unknown_model_override_and_ambiguous(monkeypatch, tmp_path):
    _configure(
        monkeypatch,
        tmp_path,
        checkpoint_files=(
            "other_model_a.safetensors",
            "other_model_b.safetensors",
        ),
    )
    with pytest.raises(PipelineError, match="multiple tela checkpoints") as ei:
        _tela_checkpoint("other_model", {})
    assert "tela_checkpoint" in str(ei.value)

    chosen = tmp_path / "models" / "diffusion_models" / "other_model_b.safetensors"
    assert _tela_checkpoint("other_model", {"tela_checkpoint": str(chosen)}) == chosen


def test_tela_pipeline_missing_checkpoint(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, checkpoint_files=())
    with pytest.raises(PipelineError, match="no tela checkpoint") as ei:
        TelaPipeline().run(
            _job(), [], tmp_path / "out", lambda p, s: None, lambda: False
        )
    assert "tela pull fl2va" in str(ei.value)


def test_tela_pipeline_missing_binary(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, stub=False)
    with pytest.raises(PipelineError, match="tela binary not found"):
        TelaPipeline().run(
            _job(), [], tmp_path / "out", lambda p, s: None, lambda: False
        )


def test_tela_pipeline_failure_surfaces_exit_code(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    with pytest.raises(PipelineError) as ei:
        TelaPipeline().run(
            _job(prompt="please FAILTEST now"),
            [],
            tmp_path / "out",
            lambda p, s: None,
            lambda: False,
        )
    assert "code 3" in str(ei.value) and "stub tela boom" in str(ei.value)


def test_tela_pipeline_timeout_kills_stub(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "WANGP_TIMEOUT_SECONDS", 1)
    with pytest.raises(PipelineError, match="timed out after 1s"):
        TelaPipeline().run(
            _job(prompt="SLEEPTEST please"),
            [],
            tmp_path / "out",
            lambda p, s: None,
            lambda: False,
        )


def test_tela_pipeline_cancel_stops_stub(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    with pytest.raises(Cancelled):
        TelaPipeline().run(
            _job(prompt="SLEEPTEST please"),
            [],
            tmp_path / "out",
            lambda p, s: None,
            lambda: True,
        )


def test_tela_checkpoint_ambiguous_then_env_override(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    diffusion = tmp_path / "models" / "diffusion_models"
    (diffusion / "minimax_h3_fl2va_pruned_other.safetensors").write_bytes(b"x")
    with pytest.raises(PipelineError, match="multiple tela checkpoints"):
        _tela_checkpoint("minimax_h3_fl2va_pruned")
    monkeypatch.setattr(config, "TELA_CHECKPOINT_FL2VA", FL2VA_FILE)
    assert _tela_checkpoint("minimax_h3_fl2va_pruned").name == FL2VA_FILE


# --------------------------------------------------------------------------- #
# Mode wiring: registry, credentials, health
# --------------------------------------------------------------------------- #
def test_tela_mode_wiring(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "WANGP_MODE", "tela")
    assert isinstance(get_pipeline(), TelaPipeline)

    info = tela_info()
    assert info["found"] is True
    assert FL2VA_FILE in info["checkpoints"] and REF2VA_FILE in info["checkpoints"]
    assert "minimax_h3_fl2va_pruned" in info["supported_models"]

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    st = credentials.save_credentials({"mode": "tela", "tela_vram_budget": "6GB"})
    assert st["mode"] == "tela" and st["tela_vram_budget"] == "6GB"
    assert config.TELA_VRAM_BUDGET == "6GB"
    credentials.save_credentials({"tela_vram_budget": ""})
    assert "tela_vram_budget" not in credentials.load_saved()


def test_health_advertises_tela(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    with TestClient(app) as client:
        body = client.get("/api/health").json()
    assert body["tela"]["found"] is True
    assert "minimax_h3_ref2va_pruned" in body["tela"]["supported_models"]


def test_build_tela_command_tolerates_garbage_fields(tmp_path):
    from app.pipeline import build_tela_command

    job = {
        "model_type": "minimax_h3_fl2va_pruned",
        "prompt": None,
        "resolution": None,
        "video_length": "xyz",
        "seed": "abc",
        "settings": {},
    }
    cmd = build_tela_command(job, [], tmp_path / "ckpt.safetensors", tmp_path / "o.mp4")
    assert cmd[cmd.index("--prompt") + 1] == ""
    assert cmd[cmd.index("--size") + 1] == "832x480"
    assert cmd[cmd.index("--frames") + 1] == "81"
    assert "--seed" not in cmd  # garbage seed -> -1 (random) -> omitted

    job["seed"] = "5"
    cmd = build_tela_command(job, [], tmp_path / "ckpt.safetensors", tmp_path / "o.mp4")
    assert cmd[cmd.index("--seed") + 1] == "5"
