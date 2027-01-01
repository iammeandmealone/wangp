"""Server-side credentials entered in the website's Credentials panel.

The panel (frontend: "Credentials" card) gives the site owner a place to put
the values only they can supply — the Colab bridge URL/token and the optional
Oris LLM key/settings — instead of editing server env vars by hand.

Storage: <DATA_DIR>/credentials.json (gitignored, chmod 0600). Secrets (the
Colab token, the LLM API key) are NEVER returned by the API — status only
reports whether one is saved. Saved values are applied to app.config at
startup and immediately on save, so the next job/health check uses them with
no restart. Env vars still work: they are the defaults, and saved values
override them field-by-field. Empty password fields mean "keep the saved
one"; explicit clear flags remove a saved secret.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path

from . import config

MODES = {"cli", "api", "colab", "tela"}  # AI only — no procedural demo mode
_DEFAULT_LLM_BASE_URL = "https://api.openai.com/v1"


def credentials_path() -> Path:
    return Path(config.DATA_DIR) / "credentials.json"


def load_saved() -> dict:
    path = credentials_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _set_llm(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    fallback_model: str | None = None,
) -> None:
    """Set Oris LLM config together with its ANTWAN_LLM_* aliases."""
    if api_key is not None:
        config.ORIS_LLM_API_KEY = api_key
        config.ANTWAN_LLM_API_KEY = api_key
    if base_url is not None:
        config.ORIS_LLM_BASE_URL = base_url
        config.ANTWAN_LLM_BASE_URL = base_url
    if model is not None:
        config.ORIS_LLM_MODEL = model
        config.ANTWAN_LLM_MODEL = model
    if fallback_model is not None:
        config.ORIS_LLM_FALLBACK_MODEL = fallback_model
        config.ANTWAN_LLM_FALLBACK_MODEL = fallback_model


def _apply(saved: dict) -> None:
    """Push saved values into config (only fields that are set). Unknown or
    empty values leave the env/default config untouched."""
    mode = str(saved.get("mode") or "").strip().lower()
    if mode in MODES:
        config.WANGP_MODE = mode
    url = str(saved.get("colab_url") or "").strip().rstrip("/")
    if url:
        config.WANGP_COLAB_URL = url
    token = str(saved.get("colab_token") or "").strip()
    if token:
        config.WANGP_COLAB_TOKEN = token
    key = str(saved.get("llm_api_key") or "").strip()
    if key:
        _set_llm(api_key=key)
    base = str(saved.get("llm_base_url") or "").strip()
    if base:
        _set_llm(base_url=base)
    model = str(saved.get("llm_model") or "").strip()
    if model:
        _set_llm(model=model)
    elif config.ORIS_LLM_API_KEY and not config.ORIS_LLM_MODEL:
        # key present (from env or saved) but no explicit model anywhere:
        # fall back to the standard good model, same rule as config.py.
        _set_llm(model=config.ORIS_LLM_MODEL_DEFAULT)
    fallback = str(saved.get("llm_fallback_model") or "").strip()
    if fallback:
        _set_llm(fallback_model=fallback)
    vram = str(saved.get("tela_vram_budget") or "").strip()
    if vram:
        config.TELA_VRAM_BUDGET = vram


def apply_saved_credentials() -> dict:
    """Apply data/credentials.json over env config. Returns what was loaded."""
    saved = load_saved()
    if saved:
        _apply(saved)
    return saved


def status() -> dict:
    """Secret-free status for GET /api/credentials (safe to show in the UI)."""
    saved = load_saved()
    return {
        "mode": config.WANGP_MODE,
        "colab_url": config.WANGP_COLAB_URL or "",
        "colab_url_set": bool(config.WANGP_COLAB_URL),
        "colab_token_set": bool(config.WANGP_COLAB_TOKEN),
        "llm_key_set": bool(config.ORIS_LLM_API_KEY),
        "llm_base_url": config.ORIS_LLM_BASE_URL,
        "llm_model": config.ORIS_LLM_MODEL or "",
        "llm_fallback_model": getattr(config, "ORIS_LLM_FALLBACK_MODEL", "") or "",
        "tela_vram_budget": getattr(config, "TELA_VRAM_BUDGET", "") or "",
        "saved": sorted(saved.keys()),
        "storage": "data/credentials.json (server-side, gitignored; secrets are never sent back to the browser)",
    }


# Field lengths are config values, not payloads: cap them so a giant token
# or model string can't bloat credentials.json (ValueError -> HTTP 422).
_MAX_FIELD_CHARS = 4096
_MAX_VRAM_CHARS = 128


def _bounded(value, field: str, limit: int = _MAX_FIELD_CHARS) -> str:
    text = str(value or "")
    if len(text) > limit:
        raise ValueError(f"{field} is too long (max {limit} characters)")
    return text


_SAVE_LOCK = threading.Lock()


def save_credentials(payload: dict) -> dict:
    # Serialized: merge-read + write + config-apply is one read-modify-write
    # cycle; concurrent panel saves must not interleave and lose fields.
    with _SAVE_LOCK:
        return _save_credentials(payload)


def _save_credentials(payload: dict) -> dict:
    """Merge a panel submission into the saved credentials and apply live.

    Field rules: colab_url / llm_base_url / llm_model / mode replace when the
    key is present (empty clears). colab_token / llm_api_key keep the saved
    value when empty, unless their clear flag is set.
    """
    saved = load_saved()

    if "mode" in payload:
        mode = _bounded(payload.get("mode"), "mode", 64).strip().lower()
        if mode:
            if mode not in MODES:
                raise ValueError(f"Unknown mode {mode!r} (use cli|api|colab|tela)")
            saved["mode"] = mode

    if "colab_url" in payload:
        url = _bounded(payload.get("colab_url"), "colab_url").strip().rstrip("/")
        if url:
            saved["colab_url"] = url
        else:
            saved.pop("colab_url", None)

    token = _bounded(payload.get("colab_token"), "colab_token").strip()
    if payload.get("clear_colab_token"):
        saved.pop("colab_token", None)
    elif token:
        saved["colab_token"] = token

    key = _bounded(payload.get("llm_api_key"), "llm_api_key").strip()
    if payload.get("clear_llm_key"):
        saved.pop("llm_api_key", None)
    elif key:
        saved["llm_api_key"] = key

    if "llm_base_url" in payload:
        base = (
            _bounded(payload.get("llm_base_url"), "llm_base_url").strip()
            or _DEFAULT_LLM_BASE_URL
        )
        saved["llm_base_url"] = base

    if "llm_model" in payload:
        model = _bounded(payload.get("llm_model"), "llm_model").strip()
        if model:
            saved["llm_model"] = model
        else:
            saved.pop("llm_model", None)

    if "tela_vram_budget" in payload:
        vram = _bounded(
            payload.get("tela_vram_budget"), "tela_vram_budget", _MAX_VRAM_CHARS
        ).strip()
        if vram:
            saved["tela_vram_budget"] = vram
        else:
            saved.pop("tela_vram_budget", None)

    if "llm_fallback_model" in payload:
        fallback = _bounded(
            payload.get("llm_fallback_model"), "llm_fallback_model"
        ).strip()
        if fallback:
            saved["llm_fallback_model"] = fallback
        else:
            saved.pop("llm_fallback_model", None)

    path = credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic write: a crash or power loss mid-write must never corrupt the
    # only copy of the saved secrets (load_saved would silently return {}
    # and every saved credential would be lost). Write a temp file in the
    # same directory, restrict it, then rename over the target.
    tmp = path.parent / (path.name + ".tmp")
    try:
        # Create it 0600 from the first byte: write_text() would create it
        # with the umask default (often world-readable) and only then chmod,
        # leaving the secrets readable for a moment.
        # A leftover tmp (crash) keeps its old mode on O_CREAT, so drop it first
        # and create the new one exclusively.
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(saved, indent=2))
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    try:
        path.chmod(0o600)
    except OSError:
        pass

    # Re-apply from a clean slate for cleared fields: if a secret was cleared
    # and it came from the file (not env), drop it from live config too.
    if payload.get("clear_colab_token") and "colab_token" not in saved:
        env_token = _env_value("WANGP_COLAB_TOKEN")
        config.WANGP_COLAB_TOKEN = env_token
    if payload.get("clear_llm_key") and "llm_api_key" not in saved:
        _set_llm(
            api_key=_env_value(
                "ORIS_LLM_API_KEY", "ANTWAN_LLM_API_KEY", "OPENAI_API_KEY"
            )
        )
        if not config.ORIS_LLM_API_KEY:
            _set_llm(model="")
    _apply(saved)
    return status()


def _env_value(*names: str) -> str:
    import os

    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def test_colab_bridge() -> dict:
    """GET the saved Colab bridge's public /bridge/health (diagnosable)."""
    base = (config.WANGP_COLAB_URL or "").rstrip("/")
    if not base:
        return {
            "ok": False,
            "reachable": False,
            "wan_found": None,
            "error": "No Colab bridge URL saved — paste the tunnel URL from your notebook first, then Save.",
        }
    req = urllib.request.Request(base + "/bridge/health", method="GET")
    if config.WANGP_COLAB_TOKEN:
        req.add_header("X-Bridge-Token", config.WANGP_COLAB_TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            # Bounded read: the health payload is a few hundred bytes; an
            # unbounded read lets a broken bridge balloon server memory.
            raw = resp.read(1_000_000)
        text = (
            raw.decode("utf-8", "replace")
            if isinstance(raw, (bytes, bytearray))
            else str(raw)
        )
        data = json.loads(text)
        return {
            "ok": True,
            "reachable": True,
            "wan_found": data.get("wan_found"),
            "wan_root": data.get("wan_root"),
            "auth_required": data.get("auth_required"),
            "gpu": data.get("gpu"),
            "cuda": data.get("cuda"),
            "jobs": data.get("jobs"),
            "error": None,
        }
    except urllib.error.HTTPError as e:
        return {
            "ok": False,
            "reachable": True,
            "wan_found": None,
            "error": f"HTTP {e.code} from the bridge — check the URL/token.",
        }
    except json.JSONDecodeError:
        return {
            "ok": False,
            "reachable": True,
            "wan_found": None,
            "error": "The bridge answered, but its health reply was not valid JSON.",
        }
    except Exception as e:  # URLError, timeout...
        return {
            "ok": False,
            "reachable": False,
            "wan_found": None,
            "error": f"Bridge unreachable at {base} ({e}) — is the Colab notebook still running, and is this its current tunnel URL?",
        }
