"""Configuration via environment variables.

Modes (WANGP_MODE):
  live  - REAL cpu processing with ffmpeg (render/animate/transform video).
          Default. No GPU needed; not AI diffusion — use cli/api for that.
  fake  - simulated pipeline, no GPU/WanGP needed. Fast stub for CI/tests.
  cli   - subprocess:  python wgp.py --process settings.json --output-dir ...
  api   - in-process:  from shared.api import init; session.submit_task(...)
See README.md "Which pipeline should you use?" for trade-offs.
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]  # repo root when run as backend/app


def _path_from_env(name: str, default: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else default


BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent

DATA_DIR = _path_from_env("DATA_DIR", REPO_ROOT / "data")
UPLOAD_DIR = DATA_DIR / "uploads"
OUTPUT_DIR = DATA_DIR / "outputs"
DB_PATH = DATA_DIR / "wangp.db"

WANGP_MODE = os.environ.get("WANGP_MODE", "live").lower()  # live | fake | cli | api
WANGP_ROOT = _path_from_env("WANGP_ROOT", REPO_ROOT / "WanGP")  # a WanGP checkout
WANGP_PYTHON = os.environ.get("WANGP_PYTHON", "python3")
WANGP_CLI_ARGS = os.environ.get("WANGP_CLI_ARGS", "").split()  # e.g. "--attention sdpa"
WANGP_TIMEOUT_SECONDS = int(os.environ.get("WANGP_TIMEOUT_SECONDS", "0") or 0)  # 0 = no timeout

# Oris (backend/app/oris.py; formerly agent.py "Studio Agent" / deepy.py):
# optional OpenAI-compatible LLM planner. Unset model -> built-in local
# rule planner. ORIS_LLM_* are the current names; AGENT_LLM_* and the
# legacy DEEPY_LLM_* env vars are kept as fallbacks.
ORIS_LLM_MODEL = (os.environ.get("ORIS_LLM_MODEL") or os.environ.get("AGENT_LLM_MODEL") or os.environ.get("DEEPY_LLM_MODEL", "")).strip()
ORIS_LLM_BASE_URL = (os.environ.get("ORIS_LLM_BASE_URL") or os.environ.get("AGENT_LLM_BASE_URL") or os.environ.get("DEEPY_LLM_BASE_URL") or "https://api.openai.com/v1")
ORIS_LLM_API_KEY = (os.environ.get("ORIS_LLM_API_KEY") or os.environ.get("AGENT_LLM_API_KEY") or os.environ.get("DEEPY_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY", "")).strip()
# compat aliases (older code/configs referenced DEEPY_LLM_*)
DEEPY_LLM_MODEL = ORIS_LLM_MODEL
DEEPY_LLM_BASE_URL = ORIS_LLM_BASE_URL
DEEPY_LLM_API_KEY = ORIS_LLM_API_KEY

FAKE_SECONDS = float(os.environ.get("WANGP_FAKE_SECONDS", "6"))
API_KEY = os.environ.get("WANGP_API_KEY", "").strip()  # if set, mutating routes need X-API-Key
MAX_UPLOAD_MB = int(os.environ.get("WANGP_MAX_UPLOAD_MB", "512"))
ALLOWED_EXTENSIONS = {
    ".mp4", ".mov", ".webm", ".mkv", ".avi",          # video (recreate / v2v control)
    ".png", ".jpg", ".jpeg", ".webp",                 # image (i2v start frame / reference)
    ".wav", ".mp3", ".flac", ".ogg",                  # audio reference / soundtrack
}


def ensure_dirs() -> None:
    for p in (UPLOAD_DIR, OUTPUT_DIR):
        p.mkdir(parents=True, exist_ok=True)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
