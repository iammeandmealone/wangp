"""Configuration via environment variables.

Modes (WANGP_MODE) — AI only (real WanGP models; no procedural renders):
  colab - HTTP bridge on a Colab GPU (default; see below).
  cli   - subprocess:  python wgp.py --process settings.json --output-dir ...
  api   - in-process:  from shared.api import init; session.submit_task(...)
  tela  - subprocess:  tela render ... (external sfumato-ai/tela binary,
          MiniMax-H3 first-class, low-VRAM streaming; see docs/TELA.md)
  colab - HTTP bridge (colab/wangp_colab_bridge.py) running WanGP on a
          Google Colab GPU runtime; set WANGP_COLAB_URL (+ token). The
          runtime can be provisioned by hand in the Colab UI, via the
          official Colab CLI, or the official Colab API — see README.
Per-job exception: model_type=antwan_native_v1 (Antwan Native, our own
from-scratch CPU model — backend/app/native_model.py) runs regardless of
WANGP_MODE; it is the one model in the catalog that is ours.
See README.md "Which pipeline should you use?" for trade-offs.
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]  # repo root when run as backend/app


def _path_from_env(name: str, default: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else default


def _env_int(name: str, default: int) -> int:
    """Parse an int env var. Missing/empty/garbage -> default: a typo'd
    environment must never crash startup with a ValueError traceback."""
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        try:
            return int(float(raw))  # tolerate "300.0"
        except (ValueError, OverflowError):  # "nan"/"inf" land here
            return default


def _env_float(name: str, default: float) -> float:
    """Parse a float env var. Missing/empty/garbage/non-finite -> default
    (NaN/inf would poison sleeps, deadlines and comparisons downstream)."""
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return (
        value
        if value == value and value not in (float("inf"), float("-inf"))
        else default
    )


BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent

DATA_DIR = _path_from_env("DATA_DIR", REPO_ROOT / "data")
UPLOAD_DIR = DATA_DIR / "uploads"
OUTPUT_DIR = DATA_DIR / "outputs"
DB_PATH = DATA_DIR / "wangp.db"

WANGP_MODE = os.environ.get(
    "WANGP_MODE", "colab"
).lower()  # cli | api | colab | tela — AI generation only
WANGP_ROOT = _path_from_env("WANGP_ROOT", REPO_ROOT / "WanGP")  # a WanGP checkout
WANGP_PYTHON = os.environ.get("WANGP_PYTHON", "python3")
# Python used only for POST /api/wangp/validate (real wgp.py --dry-run). Point it
# at the environment where WanGP's requirements (torch etc.) are installed when
# that differs from the backend's own interpreter; falls back to WANGP_PYTHON.
WANGP_DRYRUN_PYTHON = os.environ.get("WANGP_DRYRUN_PYTHON", "").strip() or WANGP_PYTHON
WANGP_VALIDATE_TIMEOUT_SECONDS = _env_int("WANGP_VALIDATE_TIMEOUT_SECONDS", 300)
WANGP_VALIDATE_PROBE_TIMEOUT_SECONDS = _env_int(
    "WANGP_VALIDATE_PROBE_TIMEOUT_SECONDS", 120
)
WANGP_CLI_ARGS = os.environ.get("WANGP_CLI_ARGS", "").split()  # e.g. "--attention sdpa"
WANGP_TIMEOUT_SECONDS = _env_int("WANGP_TIMEOUT_SECONDS", 0)  # 0 = no timeout


def _workers_from_env(raw) -> int:
    """WANGP_WORKERS parse/clamp: default 1 (serial single-GPU queue),
    max 8. Only raise it with hardware to match (multi-GPU, ample VRAM,
    api mode, or many flows at once); the Colab bridge still serializes
    generation on its side regardless of this setting."""
    try:
        value = int(raw or 1)
    except (TypeError, ValueError):
        value = 1
    return max(1, min(value, 8))


WORKERS = _workers_from_env(os.environ.get("WANGP_WORKERS", "1"))

# Colab GPU bridge (WANGP_MODE=colab): base URL of the bridge inside a Colab
# GPU runtime (a public tunnel URL, e.g. https://wangp-colab.your-tailnet.ts.net) and
# the shared token it expects (X-Bridge-Token). Both only you can supply —
# they come from your own Colab session; never commit them.
WANGP_COLAB_URL = os.environ.get("WANGP_COLAB_URL", "").strip().rstrip("/")
WANGP_COLAB_TOKEN = os.environ.get("WANGP_COLAB_TOKEN", "").strip()
WANGP_COLAB_POLL_SECONDS = _env_float("WANGP_COLAB_POLL_SECONDS", 2.0)

# tela (WANGP_MODE=tela): the external `tela` binary (sfumato-ai/tela, a
# bare-metal engine that streams weights from SSD under a VRAM budget) —
# see docs/TELA.md. MiniMax-H3 families are first-class; any model_type is
# accepted (generic dispatch, explicit checkpoint — upstream ships H3
# weights only). TELA_MODELS_DIR follows upstream's
# $TELA_MODELS layout (<dir>/diffusion_models/*.safetensors).
TELA_BIN = os.environ.get("TELA_BIN", "tela").strip() or "tela"
TELA_MODELS_DIR = _path_from_env("TELA_MODELS", Path.home() / ".tela" / "models")
TELA_VRAM_BUDGET = os.environ.get(
    "TELA_VRAM_BUDGET", ""
).strip()  # passed through to --vram-budget as-is
TELA_CHECKPOINT_FL2VA = os.environ.get(
    "TELA_CHECKPOINT_FL2VA", ""
).strip()  # exact path or filename; empty = auto-detect
TELA_CHECKPOINT_REF2VA = os.environ.get(
    "TELA_CHECKPOINT_REF2VA", ""
).strip()  # exact path or filename; empty = auto-detect

# Pipeline bundle (single download): default zip URL for Setup's one-click
# "Install pipeline bundle" button (backend/app/pipeline_bundle.py). Empty =
# the user pastes a URL in Setup. Accepts https:// (and file:// for local).
PIPELINE_BUNDLE_URL = os.environ.get("PIPELINE_BUNDLE_URL", "").strip()

# Oris LLM infrastructure (backend/app/llm.py) — Oris is Antwan's model:
# ONE OpenAI-compatible API shape, a two-model chain (a good primary,
# gpt-4o, with a cheap fast fallback, gpt-4o-mini). The model is Oris's
# only planner: just set a key and the chain activates everywhere
# (planner, /api/health, the website Credentials panel);
# ORIS_LLM_MODEL / _FALLBACK_MODEL / _BASE_URL exist only as overrides for
# self-hosted OpenAI-compatible endpoints (Ollama/LM Studio). ANTWAN_LLM_*
# env vars remain as fallbacks from the agent's brief Antwan name (the older
# AGENT_ ones stay dropped). No key and no explicit model ->
# ORIS_LLM_MODEL stays "" and Oris chat replies with setup help (nothing is
# planned or run); transient LLM failures are retried with backoff, then
# the chain falls back model-to-model, and finally Oris reports that the
# model is unreachable.
ORIS_LLM_MODEL_DEFAULT = "gpt-4o"  # good primary model
ORIS_LLM_FALLBACK_MODEL_DEFAULT = "gpt-4o-mini"  # cheap, fast fallback
ORIS_LLM_API_KEY = (
    os.environ.get("ORIS_LLM_API_KEY")
    or os.environ.get("ANTWAN_LLM_API_KEY")
    or os.environ.get("OPENAI_API_KEY", "")
).strip()
ORIS_LLM_BASE_URL = (
    os.environ.get("ORIS_LLM_BASE_URL")
    or os.environ.get("ANTWAN_LLM_BASE_URL")
    or "https://api.openai.com/v1"
).strip()
ORIS_LLM_MODEL = (
    os.environ.get("ORIS_LLM_MODEL", "") or os.environ.get("ANTWAN_LLM_MODEL", "")
).strip() or (ORIS_LLM_MODEL_DEFAULT if ORIS_LLM_API_KEY else "")
ORIS_LLM_FALLBACK_MODEL = (
    os.environ.get("ORIS_LLM_FALLBACK_MODEL", "")
    or os.environ.get("ANTWAN_LLM_FALLBACK_MODEL", "")
).strip() or ORIS_LLM_FALLBACK_MODEL_DEFAULT
ORIS_LLM_TIMEOUT_SECONDS = _env_int("ORIS_LLM_TIMEOUT_SECONDS", 0)
# 0 = auto: 20s for OpenAI, 120s for self-hosted (Ollama)
ORIS_LLM_MAX_RETRIES = _env_int(
    "ORIS_LLM_MAX_RETRIES", 2
)  # extra attempts per model on transient failures
ORIS_LLM_RETRY_BACKOFF_SECONDS = _env_float("ORIS_LLM_RETRY_BACKOFF_SECONDS", 0.5)
# app-name aliases (config.ANTWAN_LLM_* keeps working for older callers)
ANTWAN_LLM_MODEL_DEFAULT = ORIS_LLM_MODEL_DEFAULT
ANTWAN_LLM_FALLBACK_MODEL_DEFAULT = ORIS_LLM_FALLBACK_MODEL_DEFAULT
ANTWAN_LLM_API_KEY = ORIS_LLM_API_KEY
ANTWAN_LLM_BASE_URL = ORIS_LLM_BASE_URL
ANTWAN_LLM_MODEL = ORIS_LLM_MODEL
ANTWAN_LLM_FALLBACK_MODEL = ORIS_LLM_FALLBACK_MODEL

API_KEY = os.environ.get(
    "WANGP_API_KEY", ""
).strip()  # if set, mutating routes need X-API-Key
# SaaS core: per-user accounts. Off by default (single-tenant self-hosted
# behavior unchanged); ANTWAN_REQUIRE_AUTH=1 requires a user token (or the
# WANGP_API_KEY service key) on every /api route except health + auth.
REQUIRE_AUTH = os.environ.get("ANTWAN_REQUIRE_AUTH", "").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# When on, login also requires a verified email (see /api/auth/verify-email).
# Off by default; only meaningful with SMTP configured so links can arrive.
REQUIRE_VERIFIED_EMAIL = os.environ.get(
    "ANTWAN_REQUIRE_VERIFIED_EMAIL", ""
).strip().lower() in ("1", "true", "yes", "on")
# Sign-ups can be closed on hosted instances (the first account can always
# bootstrap when the table is empty; see auth.registration_open).
ALLOW_REGISTRATION = os.environ.get(
    "ANTWAN_ALLOW_REGISTRATION", "1"
).strip().lower() not in ("0", "false", "no", "off")
# HMAC secret for user tokens. Falls back to the service API key, then a
# dev-only constant — set ANTWAN_AUTH_SECRET in any real deployment
# (rotating it invalidates outstanding user tokens).
AUTH_SECRET = (
    os.environ.get("ANTWAN_AUTH_SECRET", "").strip()
    or API_KEY
    or "antwan-dev-secret-change-me"
)
AUTH_TOKEN_TTL_SECONDS = 30 * 24 * 3600
# Password-reset email (SMTP via stdlib). Unconfigured by default:
# forgot-password still mints tokens, but no mail is sent. SITE_URL is
# the public base used to build reset links in outgoing mail.
SITE_URL = os.environ.get("ANTWAN_SITE_URL", "").strip()
# Billing provider (optional, provider-neutral). Unset secret = stub mode:
# subscribe() activates instantly (dev/self-host, unchanged behavior). With
# ANTWAN_BILLING_WEBHOOK_SECRET set, subscribe records a "pending" row and
# returns a checkout URL (ANTWAN_PAYMENT_CHECKOUT_URL template with
# {user_id}/{plan} substituted); the provider then confirms by POSTing
# HMAC-signed events to /api/billing/webhook (header
# X-Billing-Signature: sha256=<hex hmac-sha256 of the raw body>).
BILLING_WEBHOOK_SECRET = os.environ.get("ANTWAN_BILLING_WEBHOOK_SECRET", "").strip()
PAYMENT_CHECKOUT_URL = os.environ.get("ANTWAN_PAYMENT_CHECKOUT_URL", "").strip()
SMTP_HOST = os.environ.get("WANGP_SMTP_HOST", "").strip()
SMTP_PORT = _env_int("WANGP_SMTP_PORT", 587)
SMTP_USER = os.environ.get("WANGP_SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("WANGP_SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("WANGP_SMTP_FROM", "").strip()
SMTP_TLS = os.environ.get("WANGP_SMTP_TLS", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MAX_UPLOAD_MB = _env_int("WANGP_MAX_UPLOAD_MB", 512)
MAX_AGENT_UPLOAD_FILES = 10  # per chat message (see main._save_agent_uploads)
MAX_JOB_UPLOAD_FILES = 10  # per job form submission (see main._save_form_uploads)
ALLOWED_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".webm",
    ".mkv",
    ".avi",  # video (recreate / v2v control)
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",  # image (i2v start frame / reference)
    ".wav",
    ".mp3",
    ".flac",
    ".ogg",  # audio reference / soundtrack
    ".m4a",
    ".aac",
}


def ensure_dirs() -> None:
    for p in (UPLOAD_DIR, OUTPUT_DIR):
        p.mkdir(parents=True, exist_ok=True)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
