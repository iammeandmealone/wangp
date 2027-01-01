"""LLM infrastructure tests against a local OpenAI-compatible stub server.

Covers the chain in app/llm.py: good primary -> cheap fallback ->
OrisModel's honest replies (setup help when unconfigured, "couldn't reach
the model" when the chain is exhausted), retries with backoff on transient
failures, no retries on hard failures, robust JSON extraction, and zero
network calls when unconfigured.
No real API is contacted (the stub is a throwaway localhost HTTP server).

Run: python -m pytest tests/test_llm.py -q
"""

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

from app import config, llm, oris  # noqa: E402

PLAN_JSON = json.dumps(
    {
        "reply": "Making it.",
        "steps": [
            {"tool": "generate_video", "params": {"prompt": "a cat on the moon"}},
            {
                "tool": "shell",
                "params": {"command": "rm -rf /"},
            },  # must be filtered out
        ],
    }
)


class _Stub:
    counts: dict = {}
    behaviors: dict = {}


def _reset():
    _Stub.counts = {}
    _Stub.behaviors = {}


def _ok(content: str):
    return (200, json.dumps({"choices": [{"message": {"content": content}}]}))


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            payload = {}
        model = payload.get("model", "")
        _Stub.counts[model] = _Stub.counts.get(model, 0) + 1
        seq = _Stub.behaviors.get(model) or [(500, '{"error":"no behavior set"}')]
        status, body = seq.pop(0) if len(seq) > 1 else seq[0]
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def stub_base_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()


_KEYS = [
    "ORIS_LLM_MODEL",
    "ANTWAN_LLM_MODEL",
    "ORIS_LLM_FALLBACK_MODEL",
    "ANTWAN_LLM_FALLBACK_MODEL",
    "ORIS_LLM_API_KEY",
    "ANTWAN_LLM_API_KEY",
    "ORIS_LLM_BASE_URL",
    "ANTWAN_LLM_BASE_URL",
    "ORIS_LLM_TIMEOUT_SECONDS",
    "ORIS_LLM_MAX_RETRIES",
    "ORIS_LLM_RETRY_BACKOFF_SECONDS",
]


@pytest.fixture(autouse=True)
def _llm_config(stub_base_url):
    original = {k: getattr(config, k) for k in _KEYS}
    _reset()
    config.ORIS_LLM_API_KEY = "sk-test"
    config.ANTWAN_LLM_API_KEY = "sk-test"
    config.ORIS_LLM_BASE_URL = stub_base_url
    config.ORIS_LLM_TIMEOUT_SECONDS = 10
    config.ORIS_LLM_MAX_RETRIES = 2
    config.ORIS_LLM_RETRY_BACKOFF_SECONDS = 0
    yield
    for k, v in original.items():
        setattr(config, k, v)


def _set_chain(primary: str, fallback: str):
    config.ORIS_LLM_MODEL = primary
    config.ANTWAN_LLM_MODEL = primary
    config.ORIS_LLM_FALLBACK_MODEL = fallback
    config.ANTWAN_LLM_FALLBACK_MODEL = fallback


def test_chain_falls_back_on_hard_failure_and_parses_fenced_plan():
    _set_chain("bad-model", "fallback-model")
    _Stub.behaviors = {
        "bad-model": [(404, '{"error":"model not found"}')],
        "fallback-model": [_ok("```json\n" + PLAN_JSON + "\n```")],
    }
    plan, planner = oris.make_plan("make a video of a cat on the moon", [])
    assert planner == "llm:fallback-model"
    assert plan["reply"] == "Making it."
    # whitelisted tools only: the stub's "shell" step is filtered out by Oris
    assert [s["tool"] for s in plan["steps"]] == ["generate_video"]
    # 404 is not retried; fallback tried exactly once
    assert _Stub.counts == {"bad-model": 1, "fallback-model": 1}


def test_transient_failure_is_retried_on_same_model():
    _set_chain("flaky-model", "")
    _Stub.behaviors = {
        "flaky-model": [
            (503, '{"error":"busy"}'),
            _ok("Here you go: " + PLAN_JSON + " — enjoy!"),
        ],
    }
    plan, planner = oris.make_plan("make a video of a cat on the moon", [])
    assert planner == "llm:flaky-model"
    assert plan["steps"][0]["tool"] == "generate_video"
    assert _Stub.counts == {"flaky-model": 2}


def test_chain_exhausted_gives_unavailable_reply():
    _set_chain("down-model", "down2-model")
    _Stub.behaviors = {
        "down-model": [(500, '{"error":"boom"}')],
        "down2-model": [(500, '{"error":"boom"}')],
    }
    plan, planner = oris.make_plan("make a video of a cat", [])
    assert planner == "model-unavailable"
    # nothing is planned locally: an honest reply, no steps
    assert plan["steps"] == [] and "reach the language model" in plan["reply"]
    # 1 initial + 2 retries per model, then the chain gives up
    assert _Stub.counts == {"down-model": 3, "down2-model": 3}


def test_no_model_configured_means_setup_reply_and_no_network():
    _set_chain("", "gpt-4o-mini")
    assert llm.model_chain() == []
    plan, planner = oris.make_plan("make a video of a cat", [])
    assert planner == "model-unconfigured"
    assert plan["steps"] == [] and "Setup" in plan["reply"]
    assert _Stub.counts == {}


def test_model_chain_dedupes_and_orders():
    _set_chain("gpt-4o", "cheap-model")
    assert llm.model_chain() == ["gpt-4o", "cheap-model"]
    _set_chain("gpt-4o", "gpt-4o")
    assert llm.model_chain() == ["gpt-4o"]
    conf = llm.configured()
    assert (
        conf["configured"] is True
        and conf["model"] == "gpt-4o"
        and conf["fallback_model"] is None
    )


def test_extract_json_object_variants():
    assert llm.extract_json_object('{"a": 1}') == {"a": 1}
    assert llm.extract_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.extract_json_object('prose {"a": 1} trailing') == {"a": 1}
    assert llm.extract_json_object("[1, 2, 3]") is None
    assert llm.extract_json_object("no json here") is None
    assert llm.extract_json_object(None) is None


def test_ollama_style_no_key_local_model_chain():
    # Ollama-style setup: OpenAI-compatible base URL, a local model name,
    # and NO api key anywhere — Oris must still use the LLM chain.
    config.ORIS_LLM_API_KEY = ""
    config.ANTWAN_LLM_API_KEY = ""
    _set_chain("llama3.1", "")
    _Stub.behaviors = {"llama3.1": [_ok(PLAN_JSON)]}
    assert llm.configured()["configured"] is True
    assert llm.configured()["model"] == "llama3.1"
    plan, planner = oris.make_plan("make a video of a cat on the moon", [])
    assert planner == "llm:llama3.1"
    assert plan["steps"][0]["tool"] == "generate_video"
    assert _Stub.counts == {"llama3.1": 1}


# --- Ollama / self-hosted endpoint behaviour -------------------------------- #


def test_failure_detail_is_kept_for_setup_and_has_no_secret():
    _set_chain("missing-model", "")
    _Stub.behaviors = {
        "missing-model": [(404, '{"error":"model \\"missing-model\\" not found"}')]
    }
    _plan, planner = oris.make_plan("make a video of a cat", [])
    assert planner == "model-unavailable"
    err = llm.last_error()
    assert "missing-model" in err and "404" in err and "not found" in err
    assert "sk-test" not in err
    assert llm.configured()["last_error"] == err


def test_self_hosted_endpoint_skips_the_openai_default_fallback():
    config.ORIS_LLM_FALLBACK_MODEL = (
        config.ORIS_LLM_FALLBACK_MODEL_DEFAULT
    )  # gpt-4o-mini
    config.ORIS_LLM_MODEL = "llama3.1"
    assert llm.model_chain() == ["llama3.1"]  # stub base URL is not OpenAI


def test_openai_endpoint_keeps_the_default_fallback():
    config.ORIS_LLM_BASE_URL = "https://api.openai.com/v1"
    config.ORIS_LLM_FALLBACK_MODEL = config.ORIS_LLM_FALLBACK_MODEL_DEFAULT
    config.ORIS_LLM_MODEL = "gpt-4o"
    assert llm.model_chain() == ["gpt-4o", "gpt-4o-mini"]


def test_timeout_is_automatic_unless_set():
    config.ORIS_LLM_TIMEOUT_SECONDS = 0
    assert llm._timeout() == llm.SELF_HOSTED_TIMEOUT_SECONDS
    config.ORIS_LLM_BASE_URL = "https://api.openai.com/v1"
    assert llm._timeout() == 20
    config.ORIS_LLM_TIMEOUT_SECONDS = 45  # explicit wins everywhere
    assert llm._timeout() == 45


def test_ping_reports_a_working_ollama_style_model():
    config.ORIS_LLM_API_KEY = ""
    config.ANTWAN_LLM_API_KEY = ""
    _set_chain("llama3.1", "")
    _Stub.behaviors = {"llama3.1": [_ok("OK")]}
    result = llm.ping()
    assert (
        result["ok"] is True and result["model"] == "llama3.1" and result["error"] == ""
    )
    assert _Stub.counts == {"llama3.1": 1}  # one request, no retries


def test_ping_reports_the_error_without_the_key():
    _set_chain("missing-model", "")
    _Stub.behaviors = {"missing-model": [(404, '{"error":"model not found"}')]}
    result = llm.ping()
    assert (
        result["ok"] is False
        and "404" in result["error"]
        and "not found" in result["error"]
    )
    assert "sk-test" not in json.dumps(result)
    assert _Stub.counts == {"missing-model": 1}


def test_ping_without_a_model_explains_what_to_enter():
    _set_chain("", "")
    result = llm.ping()
    assert result["ok"] is False and "Enter a model" in result["error"]
    assert _Stub.counts == {}


def test_test_llm_endpoint_needs_no_key_and_answers():
    from fastapi.testclient import TestClient
    from app.main import app as api

    _set_chain("llama3.1", "")
    _Stub.behaviors = {"llama3.1": [_ok("OK")]}
    with TestClient(api) as client:
        r = client.post("/api/credentials/test-llm")
    assert r.status_code == 200
    assert r.json()["ok"] is True and r.json()["model"] == "llama3.1"


def test_chat_overall_deadline_bounds_total_attempts(monkeypatch):
    """A slow endpoint can't keep one chat request retrying through the
    whole chain forever: new attempts stop starting after the budget
    (the first attempt always runs)."""
    import types

    _set_chain("m1", "m2")
    clock = {"t": 0.0}
    calls = []

    def fake_attempt(model, messages, temperature, timeout):
        calls.append(model)
        clock["t"] += 50.0  # each attempt "takes" 50s (slow self-hosted box)
        return None, True, "boom"

    fake_time = types.SimpleNamespace(
        monotonic=lambda: clock["t"], sleep=lambda s: None
    )
    monkeypatch.setattr(llm, "_attempt", fake_attempt)
    monkeypatch.setattr(llm, "time", fake_time)
    data, used = llm.chat([{"role": "user", "content": "hi"}])
    assert data is None and used is None
    # budget = max(90, 2*timeout=20) = 90s: attempt1 starts at 0, attempt2
    # at 50 (ok), attempt3 would start at 100 (>90) -> chain stops. 2, not 6.
    assert calls == ["m1", "m1"]
    assert llm.last_error()


def test_oversized_response_body_is_rejected_not_parsed():
    _set_chain("big", "")
    _Stub.behaviors["big"] = [(200, "x" * (llm._MAX_RESPONSE_BYTES + 100))]
    data, used = llm.chat([{"role": "user", "content": "hi"}])
    assert data is None and used is None


def test_ping_falls_back_to_secondary_model():
    _set_chain("bad-primary", "good-fallback")
    _Stub.behaviors = {
        "bad-primary": [(404, '{"error":"model not found"}')],
        "good-fallback": [_ok("OK")],
    }
    result = llm.ping()
    # the fallback answers, so the check passes and names the model that did
    assert result["ok"] is True and result["model"] == "good-fallback"
    assert _Stub.counts == {"bad-primary": 1, "good-fallback": 1}


def test_error_body_snippet_is_bounded():
    _set_chain("big-err", "")
    config.ORIS_LLM_MAX_RETRIES = 0
    _Stub.behaviors = {"big-err": [(500, "x" * 100_000)]}
    data, used = llm.chat([{"role": "user", "content": "hi"}])
    assert data is None and used is None
    # only a short snippet of the huge error body is kept for diagnosis
    assert 0 < len(llm.last_error()) <= 400
    assert _Stub.counts == {"big-err": 1}


def test_bogus_numeric_config_falls_back_to_defaults():
    config.ORIS_LLM_TIMEOUT_SECONDS = "not-a-number"
    assert llm._timeout() == llm.SELF_HOSTED_TIMEOUT_SECONDS  # stub URL is self-hosted
    config.ORIS_LLM_MAX_RETRIES = "bogus"
    config.ORIS_LLM_RETRY_BACKOFF_SECONDS = "bogus"
    assert llm._config_int("ORIS_LLM_MAX_RETRIES", 2) == 2
    assert llm._config_float("ORIS_LLM_RETRY_BACKOFF_SECONDS", 0.5) == 0.5


# --- host detection and the "last error" note ------------------------------- #


@pytest.mark.parametrize(
    "base,expected",
    [
        ("https://api.openai.com/v1", True),
        ("http://api.openai.com/v1", True),
        # A host that merely CONTAINS the string is not OpenAI. Substring
        # matching used to pick OpenAI-only defaults (20 s timeout, the
        # gpt-4o-mini fallback) for all of these.
        ("https://api.openai.com.evil.example/v1", False),
        ("https://proxy.example/api.openai.com/v1", False),
        ("http://api.openai.com.internal:8000/v1", False),
        ("http://localhost:11434/v1", False),
        ("", False),
    ],
)
def test_is_openai_matches_the_host_not_a_substring(base, expected, monkeypatch):
    monkeypatch.setattr(config, "ORIS_LLM_BASE_URL", base)
    assert llm._is_openai() is expected


def test_last_error_expires_instead_of_haunting_health(monkeypatch):
    llm._set_last_error("gpt-4o: 401 bad key")
    assert llm.last_error() == "gpt-4o: 401 bad key"
    assert llm.configured()["last_error"] == "gpt-4o: 401 bad key"

    # Fifteen minutes later the note is history, not diagnosis.
    now = llm.time.monotonic()
    monkeypatch.setattr(llm.time, "monotonic", lambda: now + 901)
    assert llm.last_error() == ""
    assert llm.configured()["last_error"] == ""

    llm._set_last_error("")  # a success clears it
    assert llm.last_error() == ""
