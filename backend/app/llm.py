"""LLM infrastructure for Oris (Antwan's model) — one OpenAI-compatible API
shape with a resilient model chain:

    good primary model (config.ORIS_LLM_MODEL, default gpt-4o)
      -> cheap fallback model (config.ORIS_LLM_FALLBACK_MODEL, default gpt-4o-mini)
        -> every model exhausted: OrisModel tells the user the model is
           unreachable (Oris is model-only — no offline planner)

Per model: transient failures (network errors, timeouts, HTTP 429/5xx) are
retried with exponential backoff (ORIS_LLM_MAX_RETRIES / _RETRY_BACKOFF_SECONDS);
hard failures (400/401/403/404 — bad request, bad key, unknown model) move on
to the next model immediately. Every attempt has a timeout
(ORIS_LLM_TIMEOUT_SECONDS). With no key and no explicit model the chain is
empty and no network call is made at all.

This module knows nothing about Oris tools — oris.py owns prompting and the
tool whitelist; llm.py owns transport, chain, retries and JSON extraction.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

_TRANSIENT_HTTP = {429, 500, 502, 503, 504}
# A misbehaving endpoint must not be able to stream an unbounded body into
# memory; anything past this is truncated and fails JSON parsing (retryable).
_MAX_RESPONSE_BYTES = 2_000_000
OPENAI_HOST = "api.openai.com"
# Self-hosted endpoints (Ollama, LM Studio) are slower on the first call (model load),
# so they get a longer default timeout unless ORIS_LLM_TIMEOUT_SECONDS is set.
SELF_HOSTED_TIMEOUT_SECONDS = 120
# Detail of the most recent failed chat() (no secrets; for Setup/diagnosis).
# Guarded: /api/health, Setup's Test LLM and chat requests all run on different
# threads, and an unlocked module global is read torn mid-write under load.
_last_error = ""
_last_error_at = 0.0
_last_error_lock = threading.Lock()
# A "last error" from days ago is history, not diagnosis — it stops answering.
_LAST_ERROR_TTL_SECONDS = 900


def _set_last_error(detail: str) -> None:
    global _last_error, _last_error_at
    with _last_error_lock:
        _last_error = detail or ""
        _last_error_at = time.monotonic() if detail else 0.0


def _is_openai() -> bool:
    """True only when the base URL's HOST is OpenAI's API.

    Substring matching called any base URL that merely mentioned the host
    "OpenAI" — a proxy path, a query string, or a LAN box named
    api.openai.com.internal — which then selected OpenAI-only defaults (short
    timeouts, the gpt-4o-mini fallback that a self-hosted server 404s on).
    """
    try:
        host = (
            urllib.parse.urlsplit(config.ORIS_LLM_BASE_URL or "").hostname or ""
        ).lower()
    except ValueError:  # malformed URL: not OpenAI, so the safe defaults apply
        return False
    return host == OPENAI_HOST


def _fallback_model() -> str:
    """The configured fallback. The built-in gpt-4o-mini default is only meaningful on
    OpenAI; a self-hosted endpoint (Ollama) would just 404 on it, so it is skipped there."""
    fallback = (getattr(config, "ORIS_LLM_FALLBACK_MODEL", "") or "").strip()
    if fallback == config.ORIS_LLM_FALLBACK_MODEL_DEFAULT and not _is_openai():
        return ""
    return fallback


def _config_int(name: str, default: int) -> int:
    try:
        return int(getattr(config, name, default))
    except (TypeError, ValueError):
        return default


def _config_float(name: str, default: float) -> float:
    try:
        return float(getattr(config, name, default))
    except (TypeError, ValueError):
        return default


def _timeout() -> float:
    explicit = _config_int("ORIS_LLM_TIMEOUT_SECONDS", 0)
    if explicit > 0:
        return explicit
    return 20 if _is_openai() else SELF_HOSTED_TIMEOUT_SECONDS


def model_chain() -> list[str]:
    """[primary, fallback?] — empty when no LLM is configured: OrisModel
    then replies with setup help instead of planning anything."""
    primary = (config.ORIS_LLM_MODEL or "").strip()
    if not primary:
        return []
    chain = [primary]
    fallback = _fallback_model()
    if fallback and fallback != primary:
        chain.append(fallback)
    return chain


def last_error() -> str:
    """Most recent failure detail, '' when it succeeded or the note expired."""
    with _last_error_lock:
        if _last_error and time.monotonic() - _last_error_at <= _LAST_ERROR_TTL_SECONDS:
            return _last_error
        return ""


def configured() -> dict:
    """Secret-free status for /api/health and llm_configured() callers."""
    chain = model_chain()
    return {
        "configured": bool(chain),
        "model": chain[0] if chain else None,
        "fallback_model": chain[1] if len(chain) > 1 else None,
        "model_chain": chain,
        "base_url": config.ORIS_LLM_BASE_URL,
        "timeout_seconds": _timeout(),
        "last_error": last_error(),
    }


def _attempt(model: str, messages: list, temperature: float, timeout: float):
    """One chat-completions attempt. Returns (data|None, retryable, detail)."""
    payload = {"model": model, "messages": messages, "temperature": temperature}
    headers = {"Content-Type": "application/json"}
    if config.ORIS_LLM_API_KEY:
        headers["Authorization"] = f"Bearer {config.ORIS_LLM_API_KEY}"
    req = urllib.request.Request(
        config.ORIS_LLM_BASE_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (
                json.loads(resp.read(_MAX_RESPONSE_BYTES).decode("utf-8", "replace")),
                False,
                "",
            )
    except urllib.error.HTTPError as e:
        try:
            snippet = e.read(300).decode("utf-8", "replace").strip()
        except Exception:
            snippet = ""
        detail = f"HTTP {e.code} from LLM endpoint" + (
            f": {snippet}" if snippet else ""
        )
        return None, e.code in _TRANSIENT_HTTP, detail
    except Exception as e:  # network error, timeout, malformed body: worth a retry
        return None, True, f"{type(e).__name__}: {e}"


def chat(messages: list, *, temperature: float = 0.3) -> tuple[dict | None, str | None]:
    """Send a chat request through the model chain.

    Returns (response_data, model_used) on the first success, or (None, None)
    when the chain is empty or every model/attempt failed. The last failure's
    detail is kept for last_error(), so Setup (and Oris's reply) can say why
    the model didn't answer.
    """
    timeout = _timeout()
    retries = max(0, _config_int("ORIS_LLM_MAX_RETRIES", 2))
    backoff = _config_float("ORIS_LLM_RETRY_BACKOFF_SECONDS", 0.5)
    chain = model_chain()
    if not chain:
        _set_last_error("")
        return None, None
    # Overall budget for STARTING new attempts, so a slow self-hosted
    # endpoint (120s timeout x 3 attempts x 2 models) can't keep a chat
    # request waiting ~12 minutes; the first attempt always runs.
    deadline = time.monotonic() + max(90.0, timeout * 2)
    detail = ""
    detail_model = ""
    stop = False
    for model in chain:
        for attempt in range(retries + 1):
            if (attempt or model != chain[0]) and time.monotonic() > deadline:
                stop = True
                break
            data, retryable, detail = _attempt(model, messages, temperature, timeout)
            detail_model = model
            if data is not None:
                _set_last_error("")
                return data, model
            if not retryable or attempt >= retries:
                break
            if backoff > 0:
                time.sleep(min(backoff * (2**attempt), 5.0))
        if stop:
            break
    _set_last_error(f"{detail_model}: {detail}" if detail_model else "no response")
    return None, None


def ping() -> dict:
    """Short, bounded probe that proves the endpoint and a model answer.

    Tries the primary model first, then the fallback (the same chain chat()
    would use — a working fallback shouldn't read as a broken Setup), under
    one overall budget so a dead endpoint can't hang the check for minutes.
    Used by Setup's 'Test LLM'. Never returns the API key.
    """
    chain = model_chain()
    base = config.ORIS_LLM_BASE_URL
    if not chain:
        _set_last_error("")
        return {
            "ok": False,
            "model": None,
            "base_url": base,
            "error": "No model set. Enter a model (for example llama3.1 for Ollama) in Setup.",
        }
    started = time.monotonic()
    deadline = started + 75.0
    messages = [{"role": "user", "content": "Reply with the single word OK."}]
    detail = ""
    last_model = chain[0]
    for model in chain:
        last_model = model
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        timeout = min(float(_timeout()), 60.0, remaining)
        if timeout <= 0:
            break
        data, _retryable, detail = _attempt(model, messages, 0.0, timeout)
        if data is not None:
            _set_last_error("")
            return {
                "ok": True,
                "model": model,
                "base_url": base,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "error": "",
            }
    elapsed_ms = int((time.monotonic() - started) * 1000)
    _set_last_error(f"{last_model}: {detail}" if detail else "no response")
    return {
        "ok": False,
        "model": last_model,
        "base_url": base,
        "latency_ms": elapsed_ms,
        "error": detail or "no response",
    }


def extract_json_object(content) -> dict | None:
    """Parse a JSON object out of an LLM reply: bare JSON, fenced code, or
    JSON embedded in prose. Returns None when nothing parses to an object."""
    if not isinstance(content, str):
        return None
    text = re.sub(r"^```(?:json)?|```$", "", content.strip(), flags=re.M).strip()
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except Exception:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
        return value if isinstance(value, dict) else None
    except Exception:
        return None
