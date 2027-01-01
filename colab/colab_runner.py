"""Colab runner as plain code — the notebook, translated.

`WanGP_Colab.ipynb` (the easy Run-all path) and this script do the same
steps, in the same order:

1. check the GPU                -> check_gpu()
2. clone WanGP + pip installs   -> ensure_wangp()
3. (the bridge itself is wangp_colab_bridge.py, next to this file —
    no embedded copy to drift out of sync)
4. token + tunnel               -> resolve_token() / start_tunnel()
   (Tailscale Funnel only; needs TAILSCALE_AUTHKEY + Funnel enabled on
   your tailnet. Bridge on https 443, Ollama on 8443, same hostname.)
5. start bridge in background   -> start_bridge() / wait_health()
6. Ollama for Oris (optional)   -> ensure_ollama() / start_ollama() + tunnel
7. verify local + public health -> verify(), then print the READY box
Optional between 6 and 7: `--tela [--tela-pull]` installs the tela binary
   (supported GPUs only) and optionally pulls its weights — the notebook's
   optional tela cell as code (see docs/TELA.md).

Usage (in a Colab terminal, or any GPU VM):
    git clone <this repo> && cd wangp/colab
    python colab_runner.py                # foreground; Ctrl-C stops both
    python colab_runner.py --detach       # leave bridge+tunnel running, exit
    python colab_runner.py --token my-secret --port 8001
    python colab_runner.py --detach --antwan-url https://your-antwan.example
        # ^ fully automatic end to end: pushes READY values into Antwan + runs a tiny test job
    TAILSCALE_AUTHKEY=... python colab_runner.py
        # ^ tunnels bridge+Ollama to wangp-colab.<tailnet>.ts.net via Tailscale Funnel
        #   (auth key: tailnet admin console -> Settings -> Keys; notebook: Colab Secrets)
    python colab_runner.py --tela --tela-pull
        # ^ also install tela (low-VRAM MiniMax-H3) and pull its fl2va weights
        #   (supported GPUs only: sm_86/sm_89/sm_120 release fatbins; tens of GB)

From Python (notebook cell or another script — same flags as the CLI):
    import sys; sys.path.insert(0, "/content/wangp/colab")
    from colab_runner import run
    run(["--detach"])            # returns once verified; bridge+tunnel keep
                                 # running in the background
    run([])                      # foreground: blocks the cell/process until Ctrl-C
    # IPython equivalent:  %run /content/wangp/colab/colab_runner.py --detach
    # Subprocess equivalent (unbuffered, so READY appears live):
    #   subprocess.run([sys.executable, "-u", "colab_runner.py", "--detach"])
    # `python -m colab_runner --detach` also works from this directory.
    # Colab Secrets (TAILSCALE_AUTHKEY / BRIDGE_TOKEN) are honored either way.

Then copy the READY box values into Antwan Setup -> Credentials
(mode colab, URL, token), Save, and Test Colab bridge.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

WAN_GIT_URL = "https://github.com/deepbeepmeep/WanGP"
TAILSCALE_INSTALL_URL = "https://tailscale.com/install.sh"
# Pinned to a commit, never "main"; the download must also match git's blob id
# for that commit before it is executed. Bump both together (see docs/TELA.md).
TELA_INSTALL_COMMIT = "4d3d1c55779b0a8007c13522db038dd539e9a568"
TELA_INSTALL_URL = (
    f"https://raw.githubusercontent.com/sfumato-ai/tela/{TELA_INSTALL_COMMIT}/install.sh"
)
TELA_INSTALL_BLOB = "ac80605ae217d2bc1ac01cd13f8fb38fea2bd725"
TAILSCALE_HOSTNAME = "wangp-colab"
PLACEHOLDER_TOKEN = "change-me-to-a-long-secret"
OLLAMA_MODEL = "llama3.1"
OLLAMA_PORT = 11434
# Public Ollama goes through colab/ollama_gate.py on this port, which requires
# the token as a Bearer key. Ollama itself has no auth, so it is never tunnelled.
OLLAMA_GATE_PORT = 11435
OLLAMA_INSTALL_URL = "https://ollama.com/install.sh"


# --------------------------------------------------------------------------- #
# Pure helpers (unit-tested in tests/test_colab_runner.py)
# --------------------------------------------------------------------------- #
def default_wan_root() -> str:
    return "/content/WanGP" if Path("/content").exists() else "./WanGP"


def clone_command(wan_root) -> list[str]:
    return ["git", "clone", "--depth", "1", WAN_GIT_URL, str(wan_root)]


def pip_commands(wan_root, python: str) -> list[list[str]]:
    return [
        [
            python,
            "-m",
            "pip",
            "install",
            "-q",
            "-r",
            str(Path(wan_root) / "requirements.txt"),
        ],
        [
            python,
            "-m",
            "pip",
            "install",
            "-q",
            "fastapi",
            "uvicorn",
            "python-multipart",
        ],
    ]


def bridge_command(
    python: str, bridge_path, wan_root, port: int, data_dir=None
) -> list[str]:
    cmd = [python, str(bridge_path), "--wan-root", str(wan_root), "--port", str(port)]
    if data_dir:
        cmd += ["--data-dir", str(data_dir)]
    return cmd


def ollama_pull_command(model: str = OLLAMA_MODEL) -> list[str]:
    return ["ollama", "pull", model]


def ollama_env() -> dict:
    return {**os.environ, "OLLAMA_HOST": f"127.0.0.1:{OLLAMA_PORT}"}


def credentials_payload(
    tunnel_url,
    token,
    ollama_url=None,
    ollama_model: str = OLLAMA_MODEL,
    llm_api_key: str = "",
) -> dict:
    """Antwan /api/credentials body built from the tunnels this runner opened."""
    payload = {"mode": "colab", "colab_url": tunnel_url or "", "colab_token": token}
    if ollama_url:
        payload.update(
            {
                "llm_base_url": ollama_url.rstrip("/") + "/v1",
                "llm_model": ollama_model,
                "llm_fallback_model": "",
            }
        )
        # Only send a key when there is one: an empty key would clear a saved one.
        if llm_api_key:
            payload["llm_api_key"] = llm_api_key
    return payload


_MAX_JSON_BYTES = 2_000_000  # status/result JSON is small; never read unbounded


def push_credentials(
    antwan_url: str,
    tunnel_url,
    token,
    ollama_url=None,
    ollama_model: str = OLLAMA_MODEL,
    api_key=None,
    llm_api_key: str = "",
) -> bool:
    """POST the READY values straight into Antwan (best effort, never fatal).
    `api_key` is sent when the studio requires one (ANTWAN_API_KEY)."""
    body = json.dumps(
        credentials_payload(tunnel_url, token, ollama_url, ollama_model, llm_api_key)
    ).encode()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key
    req = urllib.request.Request(
        antwan_url.rstrip("/") + "/api/credentials",
        data=body,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            json.loads(resp.read(_MAX_JSON_BYTES).decode("utf-8", "replace"))
        print(f"Credentials pushed to {antwan_url} — Antwan is ready (mode colab).")
        return True
    except Exception as e:
        print(
            f"WARNING: could not push credentials to {antwan_url} ({e})"
            " — paste the READY box into Setup manually."
        )
        return False


def test_job_fields() -> list[tuple[str, str]]:
    """Tiny/fast job that proves the whole chain (Antwan -> bridge -> GPU -> back)."""
    return [
        ("mode", "text_to_video"),
        ("prompt", "tiny end-to-end bridge test: a cat walking, slow push-in"),
        ("video_length", "24"),
        ("resolution", "640x360"),
        ("num_inference_steps", "8"),
        ("seed", "42"),
    ]


def _multipart_body(fields, boundary=None) -> tuple[bytes, str]:
    boundary = boundary or ("----wangp" + secrets.token_hex(12))
    chunks = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
        for k, v in fields
    ]
    chunks.append(f"--{boundary}--\r\n")
    return "".join(chunks).encode(), boundary


def _get_json(url: str, timeout: float = 15) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read(_MAX_JSON_BYTES).decode("utf-8", "replace"))


def send_test_job(antwan_url: str, api_key=None) -> dict:
    body, boundary = _multipart_body(test_job_fields())
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if api_key:
        headers["X-API-Key"] = api_key
    req = urllib.request.Request(
        antwan_url.rstrip("/") + "/api/jobs",
        data=body,
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read(_MAX_JSON_BYTES).decode("utf-8", "replace"))


def wait_for_job(
    antwan_url: str,
    job_id: str,
    timeout: float = 1200.0,
    interval: float = 10.0,
    get_json=_get_json,
    poll_error_tolerance: float = 120.0,
) -> dict:
    """Poll until a terminal status. A transient poll failure (tunnel blip,
    studio restart releasing the Funnel port) is tolerated for up to
    `poll_error_tolerance` seconds of *consecutive* errors before giving
    up — the job itself keeps running server-side regardless."""
    deadline = time.monotonic() + timeout
    last = ""
    error_since = None
    while True:
        try:
            job = get_json(f"{antwan_url.rstrip('/')}/api/jobs/{job_id}")
            error_since = None
        except Exception as e:
            now = time.monotonic()
            if error_since is None:
                error_since = now
            if now - error_since > poll_error_tolerance or now > deadline:
                raise RuntimeError(
                    f"test job {job_id} polling failed ({e}) while status was "
                    f"'{last or 'unknown'}' — the job may still finish; watch it in Antwan Jobs"
                ) from e
            time.sleep(interval)
            continue
        status = str(job.get("status") or "")
        if status != last:
            print(
                f"test job {str(job_id)[:8]}… -> {status} {job.get('progress', '')}% {job.get('stage') or ''}"
            )
            last = status
        if status in {"succeeded", "failed", "cancelled"}:
            return job
        if time.monotonic() > deadline:
            raise RuntimeError(
                f"test job {job_id} still '{status}' after {timeout:.0f}s"
                " — watch it in Antwan Jobs"
            )
        time.sleep(interval)


def _userdata_get(name: str) -> str:
    """Colab Secrets value by name, or "" outside Colab / when unset.
    The notebook reads TAILSCALE_AUTHKEY/BRIDGE_TOKEN from the Secrets
    panel via userdata; a terminal-launched runner must fall back to the
    same place or the panel-stored key is invisible to it."""
    try:
        from google.colab import userdata

        return (userdata.get(name) or "").strip()
    except Exception:
        return ""


def resolve_token(explicit: str | None = None, environ=None) -> str:
    """Explicit arg beats BRIDGE_TOKEN env (then Colab Secrets); placeholder/
    empty gets generated (mirrors notebook cell 4's easy mode)."""
    from_userdata = environ is None
    environ = os.environ if environ is None else environ
    token = (explicit or "").strip() or (environ.get("BRIDGE_TOKEN", "") or "").strip()
    if not token and from_userdata:
        token = _userdata_get("BRIDGE_TOKEN")
    if not token or token == PLACEHOLDER_TOKEN:
        token = secrets.token_urlsafe(24)
    return token


def resolve_tailscale_authkey(explicit: str | None = None, environ=None) -> str:
    """Tailscale auth key: explicit arg beats TAILSCALE_AUTHKEY env, which
    beats the Colab Secrets panel (same source the notebook uses).
    "" if unset everywhere."""
    from_userdata = environ is None
    environ = os.environ if environ is None else environ
    key = (explicit or "").strip() or (
        environ.get("TAILSCALE_AUTHKEY", "") or ""
    ).strip()
    if not key and from_userdata:
        key = _userdata_get("TAILSCALE_AUTHKEY")
    return key


def parse_tailscale_url(status_json: str, https_port: int = 443) -> str | None:
    """Public Funnel URL from `tailscale status --json` output, or None.
    Non-443 Funnel ports appear as an explicit :port suffix."""
    try:
        dns = (json.loads(status_json or "").get("Self") or {}).get("DNSName") or ""
    except Exception:
        return None
    dns = str(dns).rstrip(".")
    if not dns:
        return None
    url = "https://" + dns
    return url if https_port == 443 else f"{url}:{https_port}"


def tailscale_state_dir() -> str:
    return (
        "/content/tailscale-state" if Path("/content").exists() else "./tailscale-state"
    )


def tela_supported_capability(capability) -> bool:
    """True when a CUDA compute capability runs tela's RELEASE fatbins.

    Upstream ships sm_86/sm_89/sm_120 only: RTX 30/40/50 and L4-class cards
    work; T4 (7.5) needs a source build and A100 (8.0) is unsupported
    (docs/TELA.md). Unknown/None capability is treated as unsupported.
    """
    try:
        return tuple(capability) in {(8, 6), (8, 9), (12, 0)}
    except TypeError:
        return False


def _parse_compute_cap(text) -> tuple[int, int] | None:
    """'8.9' -> (8, 9); anything unparsable -> None."""
    try:
        major, _, minor = str(text).strip().partition(".")
        return (int(major), int(minor or 0))
    except (TypeError, ValueError):
        return None


def _gpu_capability(info: dict) -> tuple[int, int] | None:
    """CUDA capability for the tela gate: step-1 torch info when present,
    else nvidia-smi (mirrors the notebook tela cell's fallback)."""
    cap = info.get("capability")
    if cap:
        return tuple(cap)
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if out.returncode == 0 and out.stdout.strip():
            return _parse_compute_cap(out.stdout.splitlines()[0])
    except Exception:
        pass
    return None


def tela_pull_command(binary: str, family: str = "fl2va") -> list[str]:
    return [binary, "pull", family, "--yes"]


def gpu_warnings(info: dict) -> list[str]:
    cap = info.get("capability")
    if info.get("cuda") and cap and cap[0] < 8:
        return [
            "WARNING: pre-Ampere GPU (e.g. T4) — WanGP falls back to FP16 and many",
            "models will be very slow or OOM. Prefer an L4/A100/H100 runtime if your tier allows.",
        ]
    return []


def pause_step(enabled: bool, message: str, input_fn=input) -> None:
    """--slow mode: stop between notebook steps so each stage can be read
    (and the website checked) before the next one runs."""
    if enabled:
        try:
            input_fn(f"{message}  [Enter to continue, Ctrl-C to stop] ")
        except EOFError:
            print("\n(no interactive stdin — continuing without pausing)")


def ready_box(
    url: str | None,
    token: str,
    gpu,
    ollama_url=None,
    ollama_model: str = OLLAMA_MODEL,
    llm_api_key: str = "",
) -> str:
    lines = [
        "=" * 48,
        "READY — copy into Antwan Setup -> Credentials:",
        "Mode:  colab",
        "Colab bridge URL:   "
        + (url or "<tunnel not ready yet — see log output above>"),
        "Colab bridge token: " + token,
    ]
    if ollama_url:
        lines += [
            "LLM base URL (Ollama): " + ollama_url.rstrip("/") + "/v1",
            f"LLM model: {ollama_model}",
            "LLM API key: " + llm_api_key,
        ]
    lines += [
        f"Then Save -> Test Colab bridge (GPU: {gpu}).",
        "=" * 48,
        "Keep this Colab session alive while generating.",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Steps (mirror notebook cells 1-6)
# --------------------------------------------------------------------------- #
def health(base: str, token: str, timeout: float = 15) -> dict:
    req = urllib.request.Request(
        base.rstrip("/") + "/bridge/health", headers={"X-Bridge-Token": token}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(_MAX_JSON_BYTES).decode("utf-8", "replace"))


def _log_tail(path, limit: int = 2000) -> str:
    """Last `limit` characters of a log file, read from the end. Logs grow
    over a long session — never slurp the whole file to show its tail."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - limit * 4))  # a UTF-8 char is <= 4 bytes
            return fh.read().decode("utf-8", "replace")[-limit:]
    except OSError:
        return ""


def wait_health(
    base: str, token: str, timeout: float = 60.0, interval: float = 1.0, log_path=None
) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        try:
            return health(base, token, timeout=3)
        except Exception:
            if time.monotonic() >= deadline:
                tail = _log_tail(log_path) if log_path else ""
                raise RuntimeError(
                    f"bridge did not answer at {base} — last log lines:\n{tail}"
                ) from None
            time.sleep(interval)


def check_gpu() -> dict:
    try:
        out = subprocess.run(
            ["nvidia-smi", "-L"], capture_output=True, text=True, timeout=15
        )
        if out.returncode == 0 and out.stdout.strip():
            print("nvidia-smi:", out.stdout.strip().splitlines()[0])
    except Exception:
        pass
    try:
        import torch
    except ImportError:
        print("WARNING: torch not importable yet (install step will handle it).")
        return {"torch": None, "cuda": False, "gpu": None, "capability": None}
    cuda = bool(torch.cuda.is_available())
    info = {
        "torch": torch.__version__,
        "cuda": cuda,
        "gpu": torch.cuda.get_device_name(0) if cuda else None,
        "capability": tuple(torch.cuda.get_device_capability()) if cuda else None,
    }
    print("torch:", info["torch"], "| cuda:", cuda, "| gpu:", info["gpu"])
    for line in gpu_warnings(info):
        print(line)
    return info


def ensure_wangp(wan_root, install: bool = True, python: str | None = None) -> None:
    python = python or sys.executable
    root = Path(wan_root)
    if not (root / "wgp.py").exists():
        print(f"Cloning WanGP -> {root} (first run takes a while)…")
        subprocess.run(clone_command(root), check=True)
    if install:
        for cmd in pip_commands(root, python):
            subprocess.run(cmd, check=True)
        try:
            import torch  # noqa: F401
        except ImportError:
            subprocess.run([python, "-m", "pip", "install", "torch"], check=True)
    print("WanGP ready at", root)


def _pkill(pattern: str, *, exact: bool = False) -> None:
    """Stop earlier copies on re-run. Same narrow patterns as the notebook:
    `-f` patterns are bracketed so pkill never matches its own shell."""
    if shutil.which("pkill"):
        subprocess.run(["pkill", "-x" if exact else "-f", pattern], capture_output=True)


def fetch_pinned_tela_installer(url: str = TELA_INSTALL_URL, blob: str = TELA_INSTALL_BLOB):
    """Download tela's install.sh and return its bytes only if git's blob id
    (sha1 of b"blob <len>\\0" + body) equals the pinned one; else None."""
    import hashlib

    try:
        body = urllib.request.urlopen(url, timeout=60).read()
    except Exception as exc:  # network failure: report, never run anything
        print(f"tela installer download failed: {exc}")
        return None
    got = hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest()
    if got != blob:
        print(f"tela installer did not match its pinned checksum ({got}); not running it.")
        return None
    return body


def ensure_tailscale() -> str | None:
    """tailscale CLI path, installing via the official script if needed."""
    found = shutil.which("tailscale")
    if found:
        return found
    r = subprocess.run(
        f"curl -fsSL {TAILSCALE_INSTALL_URL} | sh",
        shell=True,
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        return None
    return shutil.which("tailscale") or (
        "/usr/bin/tailscale" if Path("/usr/bin/tailscale").exists() else None
    )


def ensure_tela() -> str | None:
    """tela binary path, installing via upstream's install.sh if needed.

    The installer fetches the sm_86/sm_89/sm_120 release fatbin and runs
    `tela doctor` itself; callers should gate on tela_supported_capability
    first so unsupported GPUs (T4/A100) fail with instructions, not a binary
    that cannot run.
    """
    found = shutil.which("tela")
    if found:
        return found
    body = fetch_pinned_tela_installer()
    if body is None:
        return None
    script = Path(tempfile.mkdtemp(prefix="tela-")) / "install.sh"
    script.write_bytes(body)
    r = subprocess.run(["sh", str(script)])
    if r.returncode != 0:
        return None
    return shutil.which("tela")


def maybe_install_tela(
    pull: bool = False, family: str = "fl2va", capability=None
) -> bool:
    """Optional notebook tela cell as code: GPU gate -> install -> doctor
    -> optional weights pull. Returns True when a tela binary is in place
    (weights pulled only when `pull` — tens of GB, never by default)."""
    if not tela_supported_capability(capability):
        print(
            f"tela release binary needs sm_86/sm_89/sm_120; this GPU reports "
            f"{capability} (T4 = 7.5 / A100 = 8.0 unsupported) — skipping tela "
            "install. The WanGP bridge above is unaffected (see docs/TELA.md)."
        )
        return False
    binary = ensure_tela()
    if not binary:
        print(
            "tela install did not complete — re-run with --tela once the "
            "connection is back (the installer prints what it needs)."
        )
        return False
    print("tela:", binary)
    subprocess.run([binary, "doctor"], check=False)
    if pull:
        print(f"pulling {family} weights (tens of GB, resumable)...")
        r = subprocess.run(tela_pull_command(binary, family))
        if r.returncode != 0:
            print("tela pull failed — re-run with --tela --tela-pull to resume.")
            return False
    else:
        print(
            "(weights not pulled: add --tela-pull to download the "
            f"{family} recipe — tens of GB)"
        )
    print(
        "tela ready: set Pipeline mode = tela in Antwan Setup -> Credentials "
        "to generate MiniMax-H3 with it (needs TELA_BIN on PATH + pulled weights)."
    )
    return True


def _start_tailscale_tunnel(
    port: int, https_port: int = 443, tailscale_authkey: str | None = None
):
    """Funnel localhost:<port> on public https <https_port> (443/8443/10000 —
    the only ports Funnel listens on). Returns (daemon_proc|None, url|None);
    proc is None when tailscaled was already running/logged in. tailscaled is
    started + logged in only when not already up, so adding the Ollama/site
    mappings never disturbs the bridge one."""
    key = resolve_tailscale_authkey(tailscale_authkey)
    if not key:
        print(
            "Tailscale needs an auth key: set TAILSCALE_AUTHKEY (Colab Secrets / env; "
            "create one in the admin console under Settings -> Keys) and make sure "
            "Funnel is enabled on your tailnet."
        )
        return None, None
    binary = ensure_tailscale()
    daemon_bin = shutil.which("tailscaled") or (
        str(Path(binary).with_name("tailscaled")) if binary else None
    )
    if not binary or not daemon_bin or not Path(daemon_bin).exists():
        print("tailscale did not install — cannot open the Funnel tunnel.")
        return None, None
    try:
        st = subprocess.run(
            [binary, "status"], capture_output=True, text=True, timeout=10
        )
        logged_in = st.returncode == 0 and "Logged out" not in (st.stdout + st.stderr)
    except Exception:
        logged_in = False
    daemon = None
    if not logged_in:
        _pkill("tailscaled", exact=True)
        daemon = subprocess.Popen(
            [
                daemon_bin,
                "--tun=userspace-networking",
                f"--statedir={tailscale_state_dir()}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(3)
        up = None
        for _attempt in range(3):  # daemon may need a moment after (re)start
            up = subprocess.run(
                [
                    binary,
                    "up",
                    f"--authkey={key}",
                    f"--hostname={TAILSCALE_HOSTNAME}",
                    "--reset",
                ],
                capture_output=True,
                text=True,
            )
            if up.returncode == 0:
                break
            time.sleep(2)
        if up.returncode != 0:
            print("  Tailscale login failed:", (up.stderr or up.stdout).strip()[-200:])
            daemon.terminate()
            return None, None
    cmd = [binary, "funnel", "--bg"]
    if https_port != 443:
        cmd.append(f"--https={https_port}")
    cmd.append(str(port))
    fn = subprocess.run(cmd, capture_output=True, text=True)
    if fn.returncode != 0:
        print(
            "  Tailscale Funnel failed (is Funnel enabled for this tailnet? It needs "
            "MagicDNS/HTTPS and the funnel node attribute in your policy):",
            (fn.stderr or fn.stdout).strip()[-300:],
        )
        if daemon is not None:
            daemon.terminate()
        return None, None
    st = subprocess.run([binary, "status", "--json"], capture_output=True, text=True)
    url = parse_tailscale_url(st.stdout, https_port)
    if url:
        print(f"\n>>> tailscale tunnel URL = {url}\n")
    else:
        print(
            "  Tailscale Funnel is up but its URL could not be read from `tailscale status`."
        )
    return daemon, url


def start_tunnel(
    port: int, https_port: int = 443, tailscale_authkey: str | None = None
):
    """Public https tunnel to localhost:<port> via Tailscale Funnel (the only
    tunnel provider). `https_port` is Funnel's public port: 443 for the
    bridge, 8443 for Ollama, 10000 for the hosted site — same hostname.
    Returns (daemon_proc|None, url|None)."""
    proc, url = _start_tailscale_tunnel(port, https_port, tailscale_authkey)
    if not url:
        print(
            f"NO TUNNEL for port {port}: Tailscale Funnel gave no URL. Fix: set "
            "TAILSCALE_AUTHKEY, enable Funnel on your tailnet, or pass --no-tunnel "
            "for local/LAN only."
        )
    return proc, url


def start_bridge(
    bridge_path, wan_root, port: int, token: str, data_dir=None, log_path="bridge.log"
):
    _pkill("[p]ython.*wangp_colab_bridge[.]py")
    time.sleep(1)
    env = {**os.environ, "BRIDGE_TOKEN": token}
    log = open(log_path, "wb")
    proc = subprocess.Popen(
        bridge_command(sys.executable, bridge_path, wan_root, port, data_dir),
        stdout=log,
        stderr=subprocess.STDOUT,
        env=env,
    )
    log.close()  # parent copy — the child owns its dup of the fd now
    print(f"bridge pid: {proc.pid} (log: {log_path}) — waiting for it to answer…")
    return proc


def ensure_ollama(model: str = OLLAMA_MODEL) -> bool:
    """Install Ollama if needed and pull the chat model. Mirrors notebook cell 6."""
    if shutil.which("ollama") is None:
        print("Installing Ollama…")
        subprocess.run(
            "apt-get update -qq && apt-get install -y -qq zstd",
            shell=True,
            capture_output=True,
        )
        subprocess.run(
            f"curl -fsSL {OLLAMA_INSTALL_URL} | sh", shell=True, capture_output=True
        )
    if shutil.which("ollama") is None:
        print(
            "Ollama did not install — Oris chat will reply with setup help "
            "until a model is configured (bridge still fine)."
        )
        return False
    print(f"Pulling {model} (first run downloads the model)…")
    subprocess.run(ollama_pull_command(model), check=False)
    return True


def start_ollama(log_path="ollama.log"):
    _pkill("^ollama serve")
    time.sleep(1)
    log = open(log_path, "wb")
    proc = subprocess.Popen(
        ["ollama", "serve"], stdout=log, stderr=subprocess.STDOUT, env=ollama_env()
    )
    log.close()  # parent copy — the child owns its dup of the fd now
    print(f"ollama pid: {proc.pid} (log: {log_path}) — waiting for it to answer…")
    for _ in range(30):
        time.sleep(1)
        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{OLLAMA_PORT}/api/tags", timeout=3
            )
            print("ollama up")
            return proc
        except Exception:
            continue
    tail = _log_tail(log_path)
    print(f"ollama did not answer — last log lines:\n{tail}")
    return proc


def start_ollama_gate(gate_token: str, log_path="ollama_gate.log"):
    """Run colab/ollama_gate.py in front of Ollama. Returns the process once it
    answers (an unauthenticated probe must get 401), else None."""
    _pkill("[p]ython.*ollama_gate[.]py")
    time.sleep(1)
    log = open(log_path, "wb")
    proc = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).with_name("ollama_gate.py")),
            "--listen-port",
            str(OLLAMA_GATE_PORT),
            "--upstream",
            f"http://127.0.0.1:{OLLAMA_PORT}",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        env={**os.environ, "OLLAMA_GATE_TOKEN": gate_token},
    )
    log.close()
    for _ in range(20):
        time.sleep(0.5)
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{OLLAMA_GATE_PORT}/api/tags", timeout=3)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:  # gate is up and refusing unauthenticated calls
                print(f"ollama gate up on :{OLLAMA_GATE_PORT} (token required)")
                return proc
        except Exception:
            continue
    print(f"ollama gate did not answer — see {log_path}")
    return None


def verify(port: int, token: str, tunnel_url: str | None) -> tuple[dict, dict | None]:
    local = health(f"http://localhost:{port}", token)
    print("local health:", local)
    if not local.get("wan_found"):
        raise RuntimeError(
            f"WanGP NOT found at {local.get('wan_root')} — re-run the clone/install step, then restart."
        )
    public = None
    if tunnel_url:
        for _ in range(10):
            try:
                public = health(tunnel_url, token)
                break
            except Exception:
                time.sleep(3)
        print("public (tunnel) health:", public)
    return local, public


def _cleanup_procs(procs) -> None:
    """Terminate started child processes, best effort, reverse start order
    (tunnels/ollama before the bridge they front). Never raises: cleanup
    must not mask the failure (or Ctrl-C) that triggered it."""
    live = []
    for proc in reversed(list(procs)):
        if proc is None:
            continue
        try:
            if proc.poll() is None:
                proc.terminate()
                live.append(proc)
        except Exception:
            pass
    for proc in live:
        try:
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _prefer_line_buffered_stdout() -> None:
    """Line-buffer stdout so step/READY lines appear promptly when the
    runner is driven from Python (subprocess pipe, notebook cell) instead
    of sitting in a block buffer. Streams without reconfigure (some
    notebook io objects) are left alone."""
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass


def main(argv=None) -> int:
    _prefer_line_buffered_stdout()
    ap = argparse.ArgumentParser(
        description="WanGP Colab bridge runner (notebook steps as code)"
    )
    ap.add_argument(
        "--wan-root",
        default=None,
        help="WanGP checkout (default /content/WanGP or ./WanGP)",
    )
    ap.add_argument(
        "--bridge",
        default=None,
        help="path to wangp_colab_bridge.py (default: next to this file)",
    )
    ap.add_argument("--port", type=int, default=8001)
    ap.add_argument(
        "--token",
        default=None,
        help="bridge token (default: BRIDGE_TOKEN env or generated)",
    )
    ap.add_argument(
        "--data-dir", default=None, help="bridge data dir (default: ./bridge_data)"
    )
    ap.add_argument("--log", default="bridge.log", help="bridge log file")
    ap.add_argument(
        "--skip-install",
        action="store_true",
        help="skip pip installs (still clones if missing)",
    )
    ap.add_argument(
        "--tailscale-authkey",
        default=None,
        help="Tailscale auth key for the Funnel tunnel (default: TAILSCALE_AUTHKEY env; "
        "notebook: Colab Secrets)",
    )
    ap.add_argument(
        "--tela",
        action="store_true",
        help="also install tela (low-VRAM MiniMax-H3 engine) if this GPU supports "
        "its release fatbins (sm_86/sm_89/sm_120); see docs/TELA.md",
    )
    ap.add_argument(
        "--tela-pull",
        action="store_true",
        help="with --tela: also pull the weights recipe (tens of GB, resumable)",
    )
    ap.add_argument(
        "--tela-family",
        default="fl2va",
        choices=["fl2va", "ref2va"],
        help="tela recipe for --tela-pull (default fl2va)",
    )
    ap.add_argument(
        "--no-tunnel", action="store_true", help="skip the tunnel (local/LAN only)"
    )
    ap.add_argument(
        "--detach",
        action="store_true",
        help="leave bridge+tunnel running and exit (like the notebook)",
    )
    ap.add_argument(
        "--slow",
        action="store_true",
        help="pause between steps so you can follow along stage by stage",
    )
    ap.add_argument(
        "--no-ollama",
        action="store_true",
        help="skip Ollama for Oris chat (chat replies with setup help; bridge unaffected)",
    )
    ap.add_argument(
        "--ollama-model",
        default=OLLAMA_MODEL,
        help="Ollama model for Oris chat (default llama3.1)",
    )
    ap.add_argument(
        "--antwan-url",
        default=None,
        help="if set, push the READY credentials into this Antwan server and run a tiny end-to-end test job",
    )
    ap.add_argument(
        "--antwan-key",
        default=None,
        help="API key for --antwan-url when the studio requires one "
        "(default: ANTWAN_API_KEY env)",
    )
    ap.add_argument(
        "--no-test-job",
        action="store_true",
        help="with --antwan-url: push credentials only, skip the test job",
    )
    args = ap.parse_args(argv)

    wan_root = args.wan_root or default_wan_root()
    bridge_path = (
        Path(args.bridge)
        if args.bridge
        else Path(__file__).resolve().with_name("wangp_colab_bridge.py")
    )
    if not bridge_path.exists():
        print(
            f"bridge file not found at {bridge_path} — keep colab_runner.py and "
            "wangp_colab_bridge.py together, or use WanGP_Colab.ipynb instead.",
            file=sys.stderr,
        )
        return 2

    print("== 1) GPU ==")
    gpu_info = check_gpu()
    pause_step(args.slow, "Step 1/7 GPU check done.")
    procs = []  # child processes to reap if a later step fails
    try:
        print("== 2) WanGP + dependencies ==")
        ensure_wangp(wan_root, install=not args.skip_install)
        pause_step(args.slow, f"Step 2/7 WanGP ready at {wan_root}.")

        token = resolve_token(args.token)
        print("== 4) Tunnel ==")
        tunnel_proc, tunnel_url = (
            (None, None)
            if args.no_tunnel
            else start_tunnel(
                args.port, https_port=443, tailscale_authkey=args.tailscale_authkey
            )
        )
        if tunnel_proc is not None:
            procs.append(tunnel_proc)
        pause_step(
            args.slow, f"Step 4/7 tunnel: {tunnel_url or 'local only (no tunnel)'}"
        )

        print("== 5) Bridge ==")
        bridge_proc = start_bridge(
            bridge_path, wan_root, args.port, token, args.data_dir, args.log
        )
        procs.append(bridge_proc)
        local = wait_health(f"http://localhost:{args.port}", token, log_path=args.log)
        print("bridge up:", local)
        pause_step(args.slow, "Step 5/7 bridge up and answering health checks.")

        ollama_proc = None
        ollama_tunnel_proc = None
        ollama_tunnel_url = None
        # Bearer token the gate checks; Antwan stores it as the LLM API key.
        ollama_gate_token = os.environ.get("OLLAMA_GATE_TOKEN", "").strip() or secrets.token_urlsafe(24)
        if args.no_ollama:
            print(
                "== 6) Ollama skipped (--no-ollama) — Oris chat replies with setup help =="
            )
        else:
            print("== 6) Ollama (Oris chat) ==")
            if ensure_ollama(args.ollama_model):
                ollama_proc = start_ollama()
                procs.append(ollama_proc)
                gate_proc = start_ollama_gate(ollama_gate_token) if not args.no_tunnel else None
                if gate_proc is not None:
                    procs.append(gate_proc)
                    ollama_tunnel_proc, ollama_tunnel_url = start_tunnel(
                        OLLAMA_GATE_PORT,
                        https_port=8443,
                        tailscale_authkey=args.tailscale_authkey,
                    )
                    if ollama_tunnel_proc is not None:
                        procs.append(ollama_tunnel_proc)
            pause_step(
                args.slow,
                f"Step 6/7 Ollama: {ollama_tunnel_url or 'local only / skipped'}",
            )

        if args.tela:
            print("== 6b) tela (optional) ==")
            maybe_install_tela(
                pull=args.tela_pull,
                family=args.tela_family,
                capability=_gpu_capability(gpu_info),
            )
            pause_step(args.slow, "Step 6b/7 tela install done (if supported).")

        print("== 7) Verify + READY ==")
        local, public = verify(args.port, token, tunnel_url)
        print(
            "\n"
            + ready_box(
                tunnel_url,
                token,
                local.get("gpu"),
                ollama_url=ollama_tunnel_url,
                ollama_model=args.ollama_model,
                llm_api_key=ollama_gate_token if ollama_tunnel_url else "",
            )
        )
        pause_step(
            args.slow,
            "Step 7/7 verified — READY box above. Open Antwan Setup and paste it in.",
        )
        if not public and not args.no_tunnel:
            print(
                "(tunnel check has not answered yet — wait a few seconds, then test in Antwan)"
            )
        if args.antwan_url:
            antwan_key = args.antwan_key or os.environ.get("ANTWAN_API_KEY") or None
            pushed = push_credentials(
                args.antwan_url,
                tunnel_url,
                token,
                ollama_tunnel_url,
                args.ollama_model,
                api_key=antwan_key,
                llm_api_key=ollama_gate_token if ollama_tunnel_url else "",
            )
            if pushed and not args.no_test_job:
                try:
                    job = send_test_job(args.antwan_url, api_key=antwan_key)
                    print(
                        f"END-TO-END test job queued: {job.get('id')} — waiting for the Colab GPU…"
                    )
                    done = wait_for_job(args.antwan_url, job["id"])
                    if done.get("status") == "succeeded":
                        print(
                            "END-TO-END OK — video generated via Colab and reachable in Antwan Jobs/Gallery."
                        )
                    else:
                        print(
                            f"END-TO-END finished with status {done.get('status')}: "
                            f"{done.get('error') or 'see Antwan Jobs'}"
                        )
                except Exception as e:
                    print(
                        f"WARNING: end-to-end test job failed ({e}) — check Antwan Jobs / bridge health."
                    )

        if args.detach:
            extra = ""
            if ollama_proc:
                extra += f", ollama pid {ollama_proc.pid}"
            if ollama_tunnel_proc:
                extra += f", ollama tunnel pid {ollama_tunnel_proc.pid}"
            print(
                f"Detached: bridge pid {bridge_proc.pid}"
                + (f", tunnel pid {tunnel_proc.pid}" if tunnel_proc else "")
                + extra
                + " still running."
            )
            return 0

    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        print(
            f"Runner stopped — bridge log: {args.log} "
            "(re-run with --slow to pause between steps).",
            file=sys.stderr,
        )
        _cleanup_procs(procs)
        return 1
    print("Running until Ctrl-C …")
    previous_sigterm_handler = None
    ollama_warned = False
    try:  # SIGTERM (notebook kernel stop, service manager) behaves like Ctrl-C

        def _sigterm_handler(signum, frame):
            raise KeyboardInterrupt

        previous_sigterm_handler = signal.signal(signal.SIGTERM, _sigterm_handler)
    except Exception:  # e.g. not the main thread (embedded notebook kernels)
        pass
    try:
        while True:
            time.sleep(1)
            if bridge_proc.poll() is not None:
                print(f"bridge exited (code {bridge_proc.returncode}) — see {args.log}")
                break
            if tunnel_proc is not None and tunnel_proc.poll() is not None:
                print(f"tunnel exited (code {tunnel_proc.returncode})")
                break
            if (
                ollama_proc is not None
                and not ollama_warned
                and ollama_proc.poll() is not None
            ):
                print(
                    f"ollama exited (code {ollama_proc.returncode}) — Oris chat "
                    "replies with setup help until a model is configured "
                    "(bridge unaffected)"
                )
                ollama_warned = True
    except KeyboardInterrupt:
        print("\nStopping…")
    finally:
        if previous_sigterm_handler is not None:
            try:
                signal.signal(signal.SIGTERM, previous_sigterm_handler)
            except Exception:
                pass
        _cleanup_procs([tunnel_proc, ollama_tunnel_proc, bridge_proc, ollama_proc])
    return 0


def run(argv=None) -> int:
    """Programmatic entry point (notebook cells / other Python code):
    identical to main() and the CLI, e.g. run(["--detach"]). With --detach
    it returns once the bridge is verified and leaves bridge+tunnel
    running in the background; without it, it blocks until Ctrl-C (handled
    gracefully: children are terminated and 0 is returned). A failed step
    prints ERROR + the bridge-log path, reaps any started children, and
    returns 1 (never an orphaned bridge/tunnel, never a bare traceback).
    SIGTERM in foreground mode is treated like Ctrl-C."""
    return main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
