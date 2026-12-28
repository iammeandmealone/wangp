"""ApiPipeline contract tests against the REAL WanGP checkout — no fakes.

Two layers:
1. Surface: the downloaded WanGP/shared/api.py really exposes the contract
   our adapter codes against (StreamMessage, GenerationResult/GenerationError,
   SessionJob.result(timeout=...), init(cli_args=...)), and our adapter feeds
   cli_args as an iterable (real WanGPSession iterates it; None crashes).
2. Real init: with a torch-capable python (WANGP_DRYRUN_PYTHON, same env as
   the real dry-run tests), run the real shared.api init() with empty
   cli_args in a subprocess and ask for default settings. Skips elsewhere,
   exactly like tests/test_wangp_dryrun.py — generation itself needs a GPU.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

WAN_ROOT = Path(os.environ.get("WANGP_ROOT") or ROOT / "WanGP")
PYTHON = os.environ.get("WANGP_DRYRUN_PYTHON") or sys.executable

pytestmark = pytest.mark.skipif(
    not (WAN_ROOT / "shared" / "api.py").exists(),
    reason=f"no WanGP checkout at {WAN_ROOT} (set WANGP_ROOT)",
)


def test_real_api_surface_matches_adapter_assumptions():
    api_src = (WAN_ROOT / "shared" / "api.py").read_text(encoding="utf-8")
    # Payload types our callbacks must handle:
    assert "class StreamMessage" in api_src
    assert "class GenerationResult" in api_src and "generated_files" in api_src
    assert "class GenerationError" in api_src
    # SessionJob.result(timeout=...) exists (raises TimeoutError when not ready):
    assert "def result(self, timeout" in api_src
    assert "class SessionJob" in api_src and "def cancel(self)" in api_src
    # init accepts cli_args and WanGPSession iterates it (None would crash):
    assert "def init(" in api_src and "cli_args" in api_src
    assert "for arg in cli_args" in api_src

    pipe_src = (ROOT / "backend" / "app" / "pipeline.py").read_text(encoding="utf-8")
    assert "cli_args=list(config.WANGP_CLI_ARGS or [])" in pipe_src
    assert "cli_args=config.WANGP_CLI_ARGS or None" not in pipe_src
    # StreamMessage objects are unwrapped via .text, not treated as str:
    assert 'getattr(line, "text", line)' in pipe_src
    # Errors come from GenerationResult.errors, cancel from result.cancelled:
    assert '"errors"' in pipe_src and '"cancelled"' in pipe_src


def _torch_available() -> bool:
    return subprocess.run([PYTHON, "-c", "import torch"],
                          capture_output=True, timeout=120).returncode == 0


def test_real_api_init_with_empty_cli_args(tmp_path):
    if not _torch_available():
        pytest.skip(f"torch not importable in {PYTHON} (set WANGP_DRYRUN_PYTHON)")
    script = (
        "import sys\n"
        "sys.path.insert(0, '__ROOT__')\n"
        "import torch\n"
        "if not torch.cuda.is_available():\n"
        "    torch.cuda.get_device_capability = lambda device=None: (8, 6)\n"
        "from shared.api import init\n"
        "session = init(root='__ROOT__', output_dir='__OUT__', cli_args=[], console_output=False)\n"
        "defaults = session.get_default_settings('ltx2_25_22B_distilled')\n"
        "print('API_INIT_OK', isinstance(defaults, dict), len(defaults))\n"
    ).replace("__ROOT__", str(WAN_ROOT)).replace("__OUT__", str(tmp_path / "out"))
    proc = subprocess.run([PYTHON, "-c", script], cwd=str(WAN_ROOT),
                          capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "API_INIT_OK True" in proc.stdout
