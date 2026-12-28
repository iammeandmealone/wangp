"""Configuration via environment variables.

Modes (WANGP_MODE):
  live  - REAL cpu processing with ffmpeg (render/animate/transform video).
          Default. No GPU needed; not AI diffusion — use cli/api for that.
  cli   - subprocess:  python wgp.py --process settings.json --output-dir ...
  api   - in-process:  from shared.api import init; session.submit_task(...)
  colab - HTTP bridge (colab/wangp_colab_bridge.py) running WanGP on a
          Google Colab GPU runtime; set WANGP_COLAB_URL (+ token). The
          runtime can be provisioned by hand in the Colab UI, via the
          official Colab CLI, or the official Colab API — see README.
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

WANGP_MODE = os.environ.get("WANGP_MODE", "live").lower()  # live | cli | api | colab
WANGP_ROOT = _path_from_env("WANGP_ROOT", REPO_ROOT / "WanGP")  # a WanGP checkout
WANGP_PYTHON = os.environ.get("WANGP_PYTHON", "python3")
# Python used only for POST /api/wangp/validate (real wgp.py --dry-run). Point it
# at the environment where WanGP's requirements (torch etc.) are installed when
# that differs from the backend's own interpreter; falls back to WANGP_PYTHON.
WANGP_DRYRUN_PYTHON = os.environ.get("WANGP_DRYRUN_PYTHON", "").strip() or WANGP_PYTHON
WANGP_VALIDATE_TIMEOUT_SECONDS = int(os.environ.get("WANGP_VALIDATE_TIMEOUT_SECONDS", "300") or 300)
WANGP_CLI_ARGS = os.environ.get("WANGP_CLI_ARGS", "").split()  # e.g. "--attention sdpa"
WANGP_TIMEOUT_SECONDS = int(os.environ.get("WANGP_TIMEOUT_SECONDS", "0") or 0)  # 0 = no timeout

# Colab GPU bridge (WANGP_MODE=colab): base URL of the bridge inside a Colab
# GPU runtime (a public tunnel URL, e.g. https://xxxx.trycloudflare.com) and
# the shared token it expects (X-Bridge-Token). Both only you can supply —
# they come from your own Colab session; never commit them.
WANGP_COLAB_URL = os.environ.get("WANGP_COLAB_URL", "").strip().rstrip("/")
WANGP_COLAB_TOKEN = os.environ.get("WANGP_COLAB_TOKEN", "").strip()
WANGP_COLAB_POLL_SECONDS = float(os.environ.get("WANGP_COLAB_POLL_SECONDS", "2") or 2)

# Oris LLM (backend/app/oris.py) — Oris is Antwan's model: ONE model, ONE
# API shape, consolidated. Antwan's brain is an OpenAI-compatible chat API
# standardised on a single model, gpt-4o-mini. Just set a key and that model
# is used everywhere (planner, /api/health, /api/oris/tools);
# ORIS_LLM_MODEL / _BASE_URL exist only as overrides for self-hosted
# OpenAI-compatible endpoints (Ollama/LM Studio). ANTWAN_LLM_* env vars
# remain as fallbacks from the agent's brief Antwan name (the older
# AGENT_/DEEPY_ ones stay dropped). No key and no explicit model ->
# ORIS_LLM_MODEL stays "" and Oris uses its built-in offline local planner
# (no API call at all); any LLM/network/parse failure also falls back to it.
ORIS_LLM_MODEL_DEFAULT = "gpt-4o-mini"  # the one model Oris standardises on
ORIS_LLM_API_KEY = (os.environ.get("ORIS_LLM_API_KEY") or os.environ.get("ANTWAN_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY", "")).strip()
ORIS_LLM_BASE_URL = (os.environ.get("ORIS_LLM_BASE_URL") or os.environ.get("ANTWAN_LLM_BASE_URL") or "https://api.openai.com/v1").strip()
ORIS_LLM_MODEL = (os.environ.get("ORIS_LLM_MODEL", "") or os.environ.get("ANTWAN_LLM_MODEL", "")).strip() or (ORIS_LLM_MODEL_DEFAULT if ORIS_LLM_API_KEY else "")
# app-name aliases (config.ANTWAN_LLM_* keeps working for older callers)
ANTWAN_LLM_MODEL_DEFAULT = ORIS_LLM_MODEL_DEFAULT
ANTWAN_LLM_API_KEY = ORIS_LLM_API_KEY
ANTWAN_LLM_BASE_URL = ORIS_LLM_BASE_URL
ANTWAN_LLM_MODEL = ORIS_LLM_MODEL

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
