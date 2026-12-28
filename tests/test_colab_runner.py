"""colab_runner.py (notebook-as-code) pure-helper tests — no network,
no subprocess launches. The full flow needs a GPU runtime (see the
notebook / runner in Colab); these cover the deterministic translation
points: tunnel URL parsing, token resolution, READY box, command
builders, GPU warnings, and health-wait failure reporting.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "colab"))

import pytest  # noqa: E402
import colab_runner as cr  # noqa: E402


def test_parse_tunnel_url():
    line = "INF | https://brave-fox-42.trycloudflare.com | ready"
    assert cr.parse_tunnel_url(line) == "https://brave-fox-42.trycloudflare.com"
    assert cr.parse_tunnel_url("no url here") is None
    assert cr.parse_tunnel_url("") is None


def test_ready_box_carries_copy_values():
    box = cr.ready_box("https://x.trycloudflare.com", "tok123", "NVIDIA L4")
    assert "READY" in box and "colab" in box
    assert "https://x.trycloudflare.com" in box and "tok123" in box and "NVIDIA L4" in box
    assert "tunnel not ready" in cr.ready_box(None, "tok123", None)


def test_resolve_token_precedence_and_generation():
    assert cr.resolve_token("explicit-tok", {"BRIDGE_TOKEN": "env-tok"}) == "explicit-tok"
    assert cr.resolve_token(None, {"BRIDGE_TOKEN": "env-tok"}) == "env-tok"
    # placeholder (notebook easy mode) and missing both generate strong tokens
    for tok in (cr.resolve_token(cr.PLACEHOLDER_TOKEN, {}), cr.resolve_token(None, {})):
        assert tok != cr.PLACEHOLDER_TOKEN and len(tok) >= 32


def test_command_builders():
    clone = cr.clone_command("/content/WanGP")
    assert clone[:2] == ["git", "clone"] and cr.WAN_GIT_URL in clone and clone[-1] == "/content/WanGP"
    pips = cr.pip_commands("/content/WanGP", "python3")
    assert "requirements.txt" in " ".join(pips[0]) and "fastapi" in " ".join(pips[1])
    cmd = cr.bridge_command("python3", "wangp_colab_bridge.py", "/content/WanGP", 8001, "bd")
    assert cmd == ["python3", "wangp_colab_bridge.py", "--wan-root", "/content/WanGP",
                   "--port", "8001", "--data-dir", "bd"]


def test_gpu_warnings_preampere_only():
    assert cr.gpu_warnings({"cuda": True, "capability": (7, 5)})  # T4-class warns
    assert cr.gpu_warnings({"cuda": True, "capability": (8, 9)}) == []
    assert cr.gpu_warnings({"cuda": False, "capability": None}) == []


def test_default_wan_root_is_wangp_dir():
    assert cr.default_wan_root().endswith("WanGP")


def test_wait_health_failure_includes_log_tail(tmp_path):
    log = tmp_path / "bridge.log"
    log.write_text("boom: import error details\n")
    with pytest.raises(RuntimeError) as ei:
        cr.wait_health("http://127.0.0.1:9", "t", timeout=1, interval=0.1, log_path=str(log))
    assert "boom: import error" in str(ei.value)


def test_pause_step_slow_mode_prompts():
    seen = []
    cr.pause_step(True, "Step 3/6 done", input_fn=lambda prompt: seen.append(prompt))
    assert seen and "Step 3/6 done" in seen[0] and "Enter" in seen[0]


def test_pause_step_disabled_never_prompts():
    def boom(prompt):
        raise AssertionError("should not prompt")
    cr.pause_step(False, "x", input_fn=boom)


def test_ollama_helpers_and_ready_box():
    assert cr.ollama_pull_command() == ["ollama", "pull", "llama3.1"]
    assert cr.ollama_env()["OLLAMA_HOST"] == "127.0.0.1:11434"
    box = cr.ready_box("https://b.trycloudflare.com", "tok", "NVIDIA L4",
                       ollama_url="https://o.trycloudflare.com")
    assert "https://o.trycloudflare.com/v1" in box and "llama3.1" in box
    assert "Ollama" not in cr.ready_box("https://b.trycloudflare.com", "tok", "L4")


def test_credentials_payload_for_automated_push():
    payload = cr.credentials_payload("https://b.trycloudflare.com", "tok",
                                     "https://o.trycloudflare.com/")
    assert payload["mode"] == "colab" and payload["colab_url"] == "https://b.trycloudflare.com"
    assert payload["colab_token"] == "tok"
    assert payload["llm_base_url"] == "https://o.trycloudflare.com/v1"
    assert payload["llm_model"] == "llama3.1" and payload["llm_fallback_model"] == ""
    assert "llm_api_key" not in payload  # keyless Ollama: never send one
    bare = cr.credentials_payload("https://b.trycloudflare.com", "tok")
    assert "llm_base_url" not in bare


def test_test_job_fields_and_multipart_body():
    fields = cr.test_job_fields()
    assert ("mode", "text_to_video") in fields
    body, _boundary = cr._multipart_body(fields, boundary="B")
    text = body.decode()
    assert 'name="mode"' in text and "text_to_video" in text and text.endswith("--B--\r\n")


def test_wait_for_job_polls_until_terminal():
    seq = iter([{"status": "queued", "progress": 0},
                {"status": "running", "progress": 40},
                {"status": "succeeded", "progress": 100}])
    job = cr.wait_for_job("http://antwan.example", "abc123", timeout=5, interval=0,
                          get_json=lambda url: next(seq))
    assert job["status"] == "succeeded"
