"""LLM infrastructure for Oris (Antwan's model) — one OpenAI-compatible API
shape with a resilient model chain:

    good primary model (config.ORIS_LLM_MODEL, default gpt-4o)
      -> cheap fallback model (config.ORIS_LLM_FALLBACK_MODEL, default gpt-4o-mini)
        -> caller falls back to Oris's built-in local planner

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
import time
import urllib.error
import urllib.request

from . import config

_TRANSIENT_HTTP = {429, 500, 502, 503, 504}
OPENAI_HOST = "api.openai.com"
# Self-hosted endpoints (Ollama, LM Studio) are slower on the first call (model load),
# so they get a longer default timeout unless ORIS_LLM_TIMEOUT_SECONDS is set.
SELF_HOSTED_TIMEOUT_SECONDS = 120
_last_error = ""  # detail of the most recent failed chat() (no secrets; for Setup/diagnosis)


def _is_openai() -> bool:
    return OPENAI_HOST in (config.ORIS_LLM_BASE_URL or "")


def _fallback_model() -> str:
    """The configured fallback. The built-in gpt-4o-mini default is only meaningful on
    OpenAI; a self-hosted endpoint (Ollama) would just 404 on it, so it is skipped there."""
    fallback = (getattr(config, "ORIS_LLM_FALLBACK_MODEL", "") or "").strip()
    if fallback == config.ORIS_LLM_FALLBACK_MODEL_DEFAULT and not _is_openai():
        return ""
    return fallback


def _timeout() -> float:
    explicit = int(getattr(config, "ORIS_LLM_TIMEOUT_SECONDS", 0) or 0)
    if explicit > 0:
        return explicit
    return 20 if _is_openai() else SELF_HOSTED_TIMEOUT_SECONDS


def model_chain() -> list[str]:
    """[primary, fallback?] — empty when no LLM is configured (local only)."""
    primary = (config.ORIS_LLM_MODEL or "").strip()
    if not primary:
        return []
    chain = [primary]
    fallback = _fallback_model()
    if fallback and fallback != primary:
        chain.append(fallback)
    return chain


def last_error() -> str:
    return _last_error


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
        "last_error": _last_error,
    }


def _attempt(model: str, messages: list, temperature: float, timeout: float):
    """One chat-completions attempt. Returns (data|None, retryable, detail)."""
    payload = {"model": model, "messages": messages, "temperature": temperature}
    headers = {"Content-Type": "application/json"}
    if config.ORIS_LLM_API_KEY:
        headers["Authorization"] = f"Bearer {config.ORIS_LLM_API_KEY}"
    req = urllib.request.Request(
        config.ORIS_LLM_BASE_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace")), False, ""
    except urllib.error.HTTPError as e:
        try:
            snippet = e.read()[:300].decode("utf-8", "replace").strip()
        except Exception:
            snippet = ""
        detail = f"HTTP {e.code} from LLM endpoint" + (f": {snippet}" if snippet else "")
        return None, e.code in _TRANSIENT_HTTP, detail
    except Exception as e:  # network error, timeout, malformed body: worth a retry
        return None, True, f"{type(e).__name__}: {e}"


def chat(messages: list, *, temperature: float = 0.3) -> tuple[dict | None, str | None]:
    """Send a chat request through the model chain.

    Returns (response_data, model_used) on the first success, or (None, None)
    when the chain is empty or every model/attempt failed. The last failure's
    detail is kept for last_error(), so Setup can say why Oris fell back.
    """
    global _last_error
    timeout = _timeout()
    retries = max(0, int(getattr(config, "ORIS_LLM_MAX_RETRIES", 2) or 0))
    backoff = float(getattr(config, "ORIS_LLM_RETRY_BACKOFF_SECONDS", 0.5) or 0)
    chain = model_chain()
    if not chain:
        _last_error = ""
        return None, None
    detail = ""
    for model in chain:
        for attempt in range(retries + 1):
            data, retryable, detail = _attempt(model, messages, temperature, timeout)
            if data is not None:
                _last_error = ""
                return data, model
            if not retryable or attempt >= retries:
                break
            if backoff > 0:
                time.sleep(min(backoff * (2 ** attempt), 5.0))
    _last_error = f"{model}: {detail}" if detail else "no response"
    return None, None


def ping() -> dict:
    """One short, no-retry request that proves the endpoint and model answer.

    Used by the Setup 'Test LLM' check. Never returns the API key.
    """
    global _last_error
    chain = model_chain()
    base = config.ORIS_LLM_BASE_URL
    if not chain:
        return {"ok": False, "model": None, "base_url": base,
                "error": "No model set. Enter a model (for example llama3.1 for Ollama) in Setup."}
    started = time.monotonic()
    model = chain[0]
    messages = [{"role": "user", "content": "Reply with the single word OK."}]
    data, _retryable, detail = _attempt(model, messages, 0.0, min(_timeout(), 60))
    elapsed_ms = int((time.monotonic() - started) * 1000)
    if data is not None:
        _last_error = ""
        return {"ok": True, "model": model, "base_url": base, "latency_ms": elapsed_ms, "error": ""}
    _last_error = f"{model}: {detail}" if detail else "no response"
    return {"ok": False, "model": model, "base_url": base, "latency_ms": elapsed_ms, "error": detail or "no response"}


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
        value = json.loads(text[start:end + 1])
        return value if isinstance(value, dict) else None
    except Exception:
        return None
