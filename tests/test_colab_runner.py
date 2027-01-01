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


def test_resolve_tailscale_authkey_precedence():
    env = {"TAILSCALE_AUTHKEY": "env-key"}
    assert cr.resolve_tailscale_authkey("explicit", env) == "explicit"  # arg beats env
    assert cr.resolve_tailscale_authkey(None, env) == "env-key"
    assert cr.resolve_tailscale_authkey(None, {}) == ""
    assert cr.resolve_tailscale_authkey("  ", {}) == ""


def test_parse_tailscale_url():
    # `tailscale status --json` -> stable public Funnel hostname; the
    # non-443 Funnel ports (8443/10000) appear as a :port suffix.
    status = '{"Self": {"DNSName": "wangp-colab.tail1234.ts.net."}}'
    assert cr.parse_tailscale_url(status) == "https://wangp-colab.tail1234.ts.net"
    assert (
        cr.parse_tailscale_url(status, 8443)
        == "https://wangp-colab.tail1234.ts.net:8443"
    )
    assert (
        cr.parse_tailscale_url(status, 10000)
        == "https://wangp-colab.tail1234.ts.net:10000"
    )
    assert cr.parse_tailscale_url('{"Self": {}}') is None
    assert cr.parse_tailscale_url("not json") is None
    assert cr.parse_tailscale_url("") is None


def test_start_tunnel_uses_tailscale_funnel_ports(monkeypatch):
    calls = []

    def fake(port, https_port=443, tailscale_authkey=None):
        calls.append((port, https_port, tailscale_authkey))
        suffix = "" if https_port == 443 else f":{https_port}"
        return object(), f"https://wangp-colab.tail1234.ts.net{suffix}"

    monkeypatch.setattr(cr, "_start_tailscale_tunnel", fake)
    proc, url = cr.start_tunnel(8001, tailscale_authkey="k")  # bridge -> 443
    assert url == "https://wangp-colab.tail1234.ts.net" and calls == [(8001, 443, "k")]
    calls.clear()
    proc, url = cr.start_tunnel(11434, https_port=8443)  # Ollama -> 8443
    assert url == "https://wangp-colab.tail1234.ts.net:8443" and calls == [
        (11434, 8443, None)
    ]


def test_tailscale_tunnel_needs_a_key(monkeypatch):
    monkeypatch.delenv("TAILSCALE_AUTHKEY", raising=False)
    # no key (secret not set) -> (None, None) before any install/login attempt
    assert cr._start_tailscale_tunnel(8001, 443) == (None, None)
    assert cr._start_tailscale_tunnel(11434, 8443, tailscale_authkey=" ") == (
        None,
        None,
    )


def test_tela_supported_capability_and_pull_command():
    # release fatbins ship sm_86/sm_89/sm_120 only (docs/TELA.md)
    for cap in [(8, 6), (8, 9), (12, 0)]:
        assert cr.tela_supported_capability(cap)
    for cap in [(7, 5), (8, 0), (9, 0), None, "nope"]:
        assert not cr.tela_supported_capability(cap)
    assert cr.tela_pull_command("tela") == ["tela", "pull", "fl2va", "--yes"]
    assert cr.tela_pull_command("/usr/local/bin/tela", "ref2va") == [
        "/usr/local/bin/tela",
        "pull",
        "ref2va",
        "--yes",
    ]


def test_ensure_tela_short_circuits_when_present(monkeypatch):
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/local/bin/tela" if name == "tela" else None
    )
    monkeypatch.setattr(
        cr.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("installer must not run")),
    )
    assert cr.ensure_tela() == "/usr/local/bin/tela"


def test_maybe_install_tela_gates_unsupported_gpu(monkeypatch):
    def boom():
        raise AssertionError("must not install on an unsupported GPU")

    monkeypatch.setattr(cr, "ensure_tela", boom)
    assert cr.maybe_install_tela(capability=(7, 5)) is False  # T4
    assert cr.maybe_install_tela(capability=None) is False  # unknown


def test_maybe_install_tela_doctor_and_optional_pull(monkeypatch):
    calls = []

    class _R:
        returncode = 0

    monkeypatch.setattr(cr, "ensure_tela", lambda: "/usr/local/bin/tela")
    monkeypatch.setattr(
        cr.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or _R()
    )
    assert cr.maybe_install_tela(pull=False, capability=(8, 6)) is True
    assert calls == [["/usr/local/bin/tela", "doctor"]]  # no weights by default
    calls.clear()
    assert cr.maybe_install_tela(pull=True, family="ref2va", capability=(8, 9)) is True
    assert calls[1] == ["/usr/local/bin/tela", "pull", "ref2va", "--yes"]


def test_ready_box_carries_copy_values():
    box = cr.ready_box("https://wangp-colab.x.ts.net", "tok123", "NVIDIA L4")
    assert "READY" in box and "colab" in box
    assert (
        "https://wangp-colab.x.ts.net" in box and "tok123" in box and "NVIDIA L4" in box
    )
    assert "tunnel not ready" in cr.ready_box(None, "tok123", None)


def test_resolve_token_precedence_and_generation():
    assert (
        cr.resolve_token("explicit-tok", {"BRIDGE_TOKEN": "env-tok"}) == "explicit-tok"
    )
    assert cr.resolve_token(None, {"BRIDGE_TOKEN": "env-tok"}) == "env-tok"
    # placeholder (notebook easy mode) and missing both generate strong tokens
    for tok in (cr.resolve_token(cr.PLACEHOLDER_TOKEN, {}), cr.resolve_token(None, {})):
        assert tok != cr.PLACEHOLDER_TOKEN and len(tok) >= 32


def test_command_builders():
    clone = cr.clone_command("/content/WanGP")
    assert (
        clone[:2] == ["git", "clone"]
        and cr.WAN_GIT_URL in clone
        and clone[-1] == "/content/WanGP"
    )
    pips = cr.pip_commands("/content/WanGP", "python3")
    assert "requirements.txt" in " ".join(pips[0]) and "fastapi" in " ".join(pips[1])
    cmd = cr.bridge_command(
        "python3", "wangp_colab_bridge.py", "/content/WanGP", 8001, "bd"
    )
    assert cmd == [
        "python3",
        "wangp_colab_bridge.py",
        "--wan-root",
        "/content/WanGP",
        "--port",
        "8001",
        "--data-dir",
        "bd",
    ]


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
        cr.wait_health(
            "http://127.0.0.1:9", "t", timeout=1, interval=0.1, log_path=str(log)
        )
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
    box = cr.ready_box(
        "https://wangp-colab.b.ts.net",
        "tok",
        "NVIDIA L4",
        ollama_url="https://wangp-colab.o.ts.net:8443",
    )
    assert "https://wangp-colab.o.ts.net:8443/v1" in box and "llama3.1" in box
    assert "Ollama" not in cr.ready_box("https://wangp-colab.b.ts.net", "tok", "L4")


def test_credentials_payload_sends_gate_token_as_llm_key():
    # The gate token is the Antwan LLM key, sent only alongside a tunnelled Ollama.
    with_key = cr.credentials_payload("https://b.ts.net", "tok", "https://o.ts.net:8443", "llama3.1", "gate-xyz")
    assert with_key["llm_api_key"] == "gate-xyz"
    assert "llm_api_key" not in cr.credentials_payload("https://b.ts.net", "tok", None, "llama3.1", "gate-xyz")


def test_credentials_payload_for_automated_push():
    payload = cr.credentials_payload(
        "https://wangp-colab.b.ts.net", "tok", "https://wangp-colab.o.ts.net:8443/"
    )
    assert (
        payload["mode"] == "colab"
        and payload["colab_url"] == "https://wangp-colab.b.ts.net"
    )
    assert payload["colab_token"] == "tok"
    assert payload["llm_base_url"] == "https://wangp-colab.o.ts.net:8443/v1"
    assert payload["llm_model"] == "llama3.1" and payload["llm_fallback_model"] == ""
    assert "llm_api_key" not in payload  # keyless Ollama: never send one
    bare = cr.credentials_payload("https://wangp-colab.b.ts.net", "tok")
    assert "llm_base_url" not in bare


def test_test_job_fields_and_multipart_body():
    fields = cr.test_job_fields()
    assert ("mode", "text_to_video") in fields
    body, _boundary = cr._multipart_body(fields, boundary="B")
    text = body.decode()
    assert (
        'name="mode"' in text and "text_to_video" in text and text.endswith("--B--\r\n")
    )


def test_wait_for_job_polls_until_terminal():
    seq = iter(
        [
            {"status": "queued", "progress": 0},
            {"status": "running", "progress": 40},
            {"status": "succeeded", "progress": 100},
        ]
    )
    job = cr.wait_for_job(
        "http://antwan.example",
        "abc123",
        timeout=5,
        interval=0,
        get_json=lambda url: next(seq),
    )
    assert job["status"] == "succeeded"


def test_secrets_fall_back_to_colab_userdata(monkeypatch):
    """A key stored in the Colab Secrets panel (the notebook's source) must
    reach a terminal-launched runner via userdata when env is unset."""
    monkeypatch.setattr(
        cr,
        "_userdata_get",
        lambda name: "tskey-from-secrets" if name == "TAILSCALE_AUTHKEY" else "",
    )
    monkeypatch.delenv("TAILSCALE_AUTHKEY", raising=False)
    assert cr.resolve_tailscale_authkey() == "tskey-from-secrets"
    # explicit env still wins over the panel
    monkeypatch.setenv("TAILSCALE_AUTHKEY", "env-key")
    assert cr.resolve_tailscale_authkey() == "env-key"
    # explicit test-style environ dicts never consult userdata (deterministic)
    monkeypatch.delenv("TAILSCALE_AUTHKEY", raising=False)
    assert cr.resolve_tailscale_authkey(None, {}) == ""


def test_token_falls_back_to_userdata_then_generates(monkeypatch):
    monkeypatch.setattr(cr, "_userdata_get", lambda name: "panel-token")
    monkeypatch.delenv("BRIDGE_TOKEN", raising=False)
    assert cr.resolve_token() == "panel-token"
    monkeypatch.setattr(cr, "_userdata_get", lambda name: "")
    generated = cr.resolve_token()
    assert generated and generated != "panel-token" and len(generated) >= 20


def test_gpu_capability_fallback_and_parse(monkeypatch):
    assert cr._parse_compute_cap("8.9") == (8, 9)
    assert cr._parse_compute_cap("7.5\n") == (7, 5)
    assert cr._parse_compute_cap("12.0") == (12, 0)
    assert cr._parse_compute_cap("n/a") is None
    assert cr._parse_compute_cap("") is None

    # torch info from step 1 wins without touching nvidia-smi
    def boom(*a, **k):
        raise AssertionError("nvidia-smi must not be called")

    monkeypatch.setattr(cr.subprocess, "run", boom)
    assert cr._gpu_capability({"capability": (8, 9)}) == (8, 9)

    # no torch info -> nvidia-smi fallback (bare VM before pip install)
    class R:
        returncode = 0
        stdout = "8.6\n"

    monkeypatch.setattr(cr.subprocess, "run", lambda *a, **k: R())
    assert cr._gpu_capability({"capability": None}) == (8, 6)
    assert (
        cr.tela_supported_capability(cr._gpu_capability({"capability": None})) is True
    )


def test_wait_health_default_timeout_matches_cold_start_headroom():
    import inspect

    default = inspect.signature(cr.wait_health).parameters["timeout"].default
    assert default >= 45  # notebook waits 45s+ for the cold bridge import


class _FakeProc:
    """Stand-in for a started bridge process (pid/poll/terminate/wait)."""

    def __init__(self, pid=4242, interrupt_on_poll=None):
        self.pid = pid
        self.terminated = False
        self._polls = 0
        self._interrupt_on_poll = interrupt_on_poll

    def poll(self):
        self._polls += 1
        if (
            self._interrupt_on_poll is not None
            and self._polls == self._interrupt_on_poll
        ):
            raise KeyboardInterrupt
        return None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminated = True


def _stub_main_steps(monkeypatch, bridge_proc):
    monkeypatch.setattr(
        cr,
        "check_gpu",
        lambda: {"torch": "fake", "cuda": True, "gpu": "FakeGPU", "capability": (8, 9)},
    )
    monkeypatch.setattr(cr, "ensure_wangp", lambda *a, **k: None)
    monkeypatch.setattr(cr, "resolve_token", lambda explicit=None: "test-token")
    monkeypatch.setattr(cr, "start_bridge", lambda *a, **k: bridge_proc)
    monkeypatch.setattr(
        cr, "wait_health", lambda *a, **k: {"wan_found": True, "gpu": "FakeGPU"}
    )
    monkeypatch.setattr(
        cr,
        "verify",
        lambda *a, **k: (
            {"wan_found": True, "gpu": "FakeGPU", "wan_root": "/fake/WanGP"},
            {"wan_found": True},
        ),
    )


def _base_argv(tmp_path, detach=True):
    argv = [
        "--no-tunnel",
        "--no-ollama",
        "--skip-install",
        "--wan-root",
        str(tmp_path / "WanGP"),
        "--log",
        str(tmp_path / "bridge.log"),
    ]
    return (["--detach"] + argv) if detach else argv


def test_run_from_python_detached(monkeypatch, tmp_path, capsys):
    """run(['--detach', ...]) in-process: verifies, prints READY, returns 0
    and leaves the bridge running (the notebook-cell usage)."""
    bridge = _FakeProc()
    _stub_main_steps(monkeypatch, bridge)
    assert callable(cr.run)
    assert cr.run(_base_argv(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "READY" in out and "test-token" in out and "bridge pid 4242" in out
    assert bridge.terminated is False  # detached: bridge keeps running


def test_run_from_python_foreground_ctrl_c(monkeypatch, tmp_path, capsys):
    """Foreground run from Python: Ctrl-C (KeyboardInterrupt) is caught,
    children are terminated, and run() returns 0 instead of raising."""
    bridge = _FakeProc(interrupt_on_poll=2)
    _stub_main_steps(monkeypatch, bridge)
    monkeypatch.setattr(cr.time, "sleep", lambda _s: None)
    assert cr.run(_base_argv(tmp_path, detach=False)) == 0
    assert bridge.terminated is True
    assert "Stopping" in capsys.readouterr().out


def test_prefer_line_buffered_stdout_tolerates_streams(monkeypatch):
    class Fake:
        def __init__(self):
            self.kwargs = None

        def reconfigure(self, **kw):
            self.kwargs = kw

    fake = Fake()
    monkeypatch.setattr(cr.sys, "stdout", fake)
    cr._prefer_line_buffered_stdout()
    assert fake.kwargs == {"line_buffering": True}
    # streams without reconfigure (e.g. notebook io objects) are tolerated
    monkeypatch.setattr(cr.sys, "stdout", object())
    cr._prefer_line_buffered_stdout()


def test_python_m_colab_runner_help():
    """`python -m colab_runner --help` works from the colab/ directory."""
    import subprocess

    colab_dir = Path(__file__).resolve().parents[1] / "colab"
    r = subprocess.run(
        [sys.executable, "-m", "colab_runner", "--help"],
        cwd=str(colab_dir),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 0
    assert "--detach" in r.stdout


def test_run_failure_reaps_bridge_and_returns_1(monkeypatch, tmp_path, capsys):
    """A failed step (verify) must not leave an orphaned bridge behind:
    run() prints ERROR + log hint to stderr, reaps children, returns 1."""
    bridge = _FakeProc()
    _stub_main_steps(monkeypatch, bridge)

    def boom(*a, **k):
        raise RuntimeError("WanGP NOT found at /fake/WanGP")

    monkeypatch.setattr(cr, "verify", boom)
    assert cr.run(_base_argv(tmp_path)) == 1
    assert bridge.terminated is True
    err = capsys.readouterr().err
    assert "ERROR" in err and "WanGP NOT found" in err and "bridge.log" in err


def test_run_early_failure_returns_1_without_traceback(monkeypatch, tmp_path, capsys):
    """Even the clone/install step failing is a clean exit 1, not a traceback."""
    _stub_main_steps(monkeypatch, _FakeProc())

    def boom(*a, **k):
        raise RuntimeError("clone failed: network unreachable")

    monkeypatch.setattr(cr, "ensure_wangp", boom)
    assert cr.run(_base_argv(tmp_path, detach=False)) == 1
    err = capsys.readouterr().err
    assert "ERROR" in err and "clone failed" in err and "Traceback" not in err


def test_pause_step_eof_continues(monkeypatch, capsys):
    """--slow with closed stdin (EOFError from input) continues the run
    instead of crashing it."""

    def eof_input(_prompt=""):
        raise EOFError

    cr.pause_step(True, "step done.", input_fn=eof_input)
    assert "continuing without pausing" in capsys.readouterr().out


def test_run_from_python_foreground_sigterm_handler(monkeypatch, tmp_path):
    """Foreground mode installs a SIGTERM handler that behaves like Ctrl-C
    and restores the previous handler afterwards."""
    bridge = _FakeProc(interrupt_on_poll=2)
    _stub_main_steps(monkeypatch, bridge)
    monkeypatch.setattr(cr.time, "sleep", lambda _s: None)
    calls = []

    def fake_signal(sig, handler):
        calls.append((sig, handler))
        return "previous-handler"

    monkeypatch.setattr(cr.signal, "signal", fake_signal)
    assert cr.run(_base_argv(tmp_path, detach=False)) == 0
    assert [c[0] for c in calls] == [cr.signal.SIGTERM, cr.signal.SIGTERM]
    assert calls[1][1] == "previous-handler"  # restored after the loop
    with pytest.raises(KeyboardInterrupt):
        calls[0][1](cr.signal.SIGTERM, None)


def test_runner_launches_real_bridge_detached(tmp_path):
    """Integration smoke: start the REAL bridge subprocess through the
    runner's own helpers (start_bridge -> wait_health -> verify), prove a
    wrong-token job POST is 401, then shut it down. Uses a stub WanGP
    checkout (wgp.py present) — generation itself needs a GPU runtime."""
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    pytest.importorskip("multipart")
    import socket
    import urllib.error
    import urllib.request

    wan = tmp_path / "WanGP"
    wan.mkdir()
    (wan / "wgp.py").write_text("# stub checkout for the bridge health check\n")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    bridge_path = Path(cr.__file__).resolve().with_name("wangp_colab_bridge.py")
    log_path = tmp_path / "bridge.log"
    proc = cr.start_bridge(
        bridge_path,
        wan,
        port,
        "smoke-token",
        data_dir=tmp_path / "bridge_data",
        log_path=str(log_path),
    )
    try:
        health = cr.wait_health(
            f"http://127.0.0.1:{port}",
            "smoke-token",
            timeout=25,
            log_path=str(log_path),
        )
        assert health["ok"] is True and health["wan_found"] is True
        _local, public = cr.verify(port, "smoke-token", None)
        assert public is None
        body, boundary = cr._multipart_body([("settings", "{}")])
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/bridge/jobs",
            data=body,
            method="POST",
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "X-Bridge-Token": "wrong-token",
            },
        )
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(req, timeout=10)
        assert excinfo.value.code == 401
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


def test_get_json_reads_are_bounded(monkeypatch):
    # status JSON reads must pass an explicit cap (never read-unbounded)
    import urllib.request

    seen = {}

    class FakeResp:
        def read(self, n=-1):
            seen["n"] = n
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout=None, **k: FakeResp()
    )
    assert cr._get_json("http://studio.test/api/jobs") == {"ok": True}
    assert 0 < seen["n"] <= 2_000_000


def test_log_tail_reads_from_the_end_bounded(tmp_path):
    # log tails must not slurp a whole (potentially huge) session log
    big = tmp_path / "big.log"
    big.write_text("a" * 10_000 + "TAIL-MARKER", encoding="utf-8")
    tail = cr._log_tail(big)
    assert len(tail) == 2000 and tail.endswith("TAIL-MARKER")
    small = tmp_path / "small.log"
    small.write_text("short", encoding="utf-8")
    assert cr._log_tail(small) == "short"
    assert cr._log_tail(tmp_path / "missing.log") == ""


def test_wait_for_job_tolerates_transient_poll_errors():
    # a tunnel blip mid-poll must not fail the end-to-end check: the job
    # keeps running server-side while the runner rides out the blip
    seq = iter(
        [
            RuntimeError("tunnel blip"),
            RuntimeError("tunnel blip"),
            {"status": "running", "progress": 40},
            RuntimeError("blip again"),
            {"status": "succeeded", "progress": 100},
        ]
    )

    def flaky(url):
        item = next(seq)
        if isinstance(item, Exception):
            raise item
        return item

    job = cr.wait_for_job(
        "http://antwan.example",
        "abc123",
        timeout=30,
        interval=0,
        get_json=flaky,
        poll_error_tolerance=10,
    )
    assert job["status"] == "succeeded"


def test_wait_for_job_persistent_poll_failure_raises():
    def always_down(url):
        raise RuntimeError("connection refused")

    with pytest.raises(RuntimeError, match="polling failed"):
        cr.wait_for_job(
            "http://antwan.example",
            "abc123",
            timeout=30,
            interval=0,
            get_json=always_down,
            poll_error_tolerance=0,
        )


def _capture_headers(monkeypatch, payload: bytes):
    import urllib.request

    seen: dict = {}

    class Resp:
        def read(self, n=-1):
            return payload

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake(req, timeout=None, **kw):
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        return Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return seen


def test_push_credentials_and_test_job_send_api_key_when_given(monkeypatch):
    # without a key the automatic --antwan-url push silently failed against
    # key-protected studios; the header must be sent when one is provided
    seen = _capture_headers(monkeypatch, b"{}")
    assert (
        cr.push_credentials("http://a.test", "https://t.test", "tok", api_key="sekret")
        is True
    )
    assert seen["headers"].get("x-api-key") == "sekret"

    seen2 = _capture_headers(monkeypatch, b"{}")
    assert cr.push_credentials("http://a.test", "https://t.test", "tok") is True
    assert "x-api-key" not in seen2["headers"]

    seen3 = _capture_headers(monkeypatch, b'{"id": "j1"}')
    assert cr.send_test_job("http://a.test", api_key="sekret")["id"] == "j1"
    assert seen3["headers"].get("x-api-key") == "sekret"


ROOT = Path(__file__).resolve().parents[1]


def test_tela_pin_and_kill_patterns_agree_across_colab_files():
    # The notebook, runner, verify script and doc must pin the same tela commit
    # and blob, and use the same narrowed pkill patterns (drift = silent mismatch).
    files = {
        "notebook": (ROOT / "colab" / "notebook_src.py").read_text(encoding="utf-8"),
        "verify": (ROOT / "tools" / "verify_tela_gpu.sh").read_text(encoding="utf-8"),
        "doc": (ROOT / "docs" / "TELA.md").read_text(encoding="utf-8"),
        "runner": (ROOT / "colab" / "colab_runner.py").read_text(encoding="utf-8"),
    }
    for name, text in files.items():
        assert cr.TELA_INSTALL_COMMIT in text, name
        assert cr.TELA_INSTALL_BLOB in text, name
        assert "/main/install.sh" not in text, name
    for pattern in ("[p]ython.*wangp_colab_bridge[.]py", "^ollama serve"):
        assert pattern in files["notebook"] and pattern in files["runner"], pattern
    assert "tailscaled" in files["notebook"] and "tailscaled" in files["runner"]


def test_pinned_tela_installer_refused_on_checksum_mismatch(monkeypatch):
    import io

    monkeypatch.setattr(cr.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"rm -rf /\n"))
    assert cr.fetch_pinned_tela_installer() is None  # wrong bytes never reach `sh`
