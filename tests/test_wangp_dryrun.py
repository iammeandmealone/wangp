"""Real-WanGP settings validation (skipped unless a WanGP checkout + torch
are available). Feeds settings produced by our build_settings() into the
real `wgp.py --process <settings> --dry-run --offline` and requires real
WanGP to mark them [OK]. This is the strongest settings check possible
without a GPU: generation itself needs CUDA + model downloads.

Run it for real with:
    WANGP_ROOT=/path/to/WanGP WANGP_DRYRUN_PYTHON=/path/to/wangp-python \\
        python -m pytest tests/test_wangp_dryrun.py -q
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")

from app.pipeline import build_settings  # noqa: E402

WAN_ROOT = Path(os.environ.get("WANGP_ROOT") or Path(__file__).resolve().parents[1] / "WanGP")
PYTHON = os.environ.get("WANGP_DRYRUN_PYTHON") or sys.executable

pytestmark = pytest.mark.skipif(
    not (WAN_ROOT / "wgp.py").exists(),
    reason=f"no WanGP checkout at {WAN_ROOT} (set WANGP_ROOT)",
)

# wgp.py hard-queries CUDA capability at startup even for --dry-run; on a
# GPU-less box, patch just that probe so validation can run on CPU.
WRAPPER = """
import runpy, sys
import torch
if not torch.cuda.is_available():
    torch.cuda.get_device_capability = lambda device=None: (8, 6)
sys.argv = ["wgp.py", "--process", sys.argv[1], "--dry-run", "--offline"]
runpy.run_path("wgp.py", run_name="__main__")
"""


def _torch_available() -> bool:
    return subprocess.run([PYTHON, "-c", "import torch"],
                          capture_output=True, timeout=120).returncode == 0


@pytest.fixture(scope="module", autouse=True)
def _require_torch():
    if not _torch_available():
        pytest.skip(f"torch not importable in {PYTHON} (set WANGP_DRYRUN_PYTHON)")


def _tiny_mp4(dest: Path) -> Path:
    from imageio_ffmpeg import get_ffmpeg_exe
    subprocess.run([get_ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
                    "color=c=red:s=160x90:d=0.5:r=12", "-pix_fmt", "yuv420p", str(dest)],
                   check=True, capture_output=True)
    return dest


def _tiny_png(dest: Path) -> Path:
    from PIL import Image
    Image.new("RGB", (832, 480), (70, 110, 180)).save(dest)
    return dest


def _dry_run(settings: dict, tmp_path: Path) -> subprocess.CompletedProcess:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    wrapper = tmp_path / "run_dryrun.py"
    wrapper.write_text(WRAPPER, encoding="utf-8")
    return subprocess.run([PYTHON, str(wrapper), str(settings_path)],
                          cwd=str(WAN_ROOT), capture_output=True, text=True, timeout=300)


def test_real_wangp_validates_text_to_video_settings(tmp_path):
    settings = build_settings(
        {"mode": "text_to_video", "prompt": "a lighthouse at sunset",
         "model_type": "ltx2_25_22B_distilled", "resolution": "832x480",
         "video_length": 81, "num_inference_steps": 8, "seed": -1,
         "negative_prompt": "", "settings": {}}, [])
    result = _dry_run(settings, tmp_path)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert "[OK]" in result.stdout and "1/1 task(s) valid" in result.stdout


def test_real_wangp_validates_video_recreate_settings(tmp_path):
    ref = _tiny_mp4(tmp_path / "ref.mp4")
    settings = build_settings(
        {"mode": "video_recreate", "prompt": "same motion, neon night",
         "model_type": "vace_14B", "resolution": "832x480",
         "video_length": 81, "num_inference_steps": 30, "seed": -1,
         "negative_prompt": "", "settings": {}}, [ref])
    assert settings["video_guide"] == str(ref) and settings["video_prompt_type"] == "V"
    result = _dry_run(settings, tmp_path)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert "[OK]" in result.stdout and "1/1 task(s) valid" in result.stdout


def test_real_wangp_validates_image_to_video_settings(tmp_path):
    start = _tiny_png(tmp_path / "start.png")
    settings = build_settings(
        {"mode": "image_to_video", "prompt": "camera slowly pushes in",
         "model_type": "i2v_2_2", "resolution": "832x480",
         "video_length": 81, "num_inference_steps": 30, "seed": -1,
         "negative_prompt": "", "settings": {}}, [start])
    assert settings["image_start"] == str(start) and settings["image_prompt_type"] == "S"
    result = _dry_run(settings, tmp_path)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert "[OK]" in result.stdout and "1/1 task(s) valid" in result.stdout


def test_real_wangp_validates_text_to_image_settings(tmp_path):
    settings = build_settings(
        {"mode": "text_to_image", "prompt": "a lighthouse at sunset",
         "model_type": "krea2_turbo", "resolution": "832x480",
         "video_length": 81, "num_inference_steps": 8, "seed": -1,
         "negative_prompt": "", "settings": {}}, [])
    result = _dry_run(settings, tmp_path)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert "[OK]" in result.stdout and "1/1 task(s) valid" in result.stdout
