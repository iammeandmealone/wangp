"""Colab runner as plain code — the notebook, translated.

`WanGP_Colab.ipynb` (the easy Run-all path) and this script do the same
steps, in the same order:

1. check the GPU                -> check_gpu()
2. clone WanGP + pip installs   -> ensure_wangp()
3. (the bridge itself is wangp_colab_bridge.py, next to this file —
    no embedded copy to drift out of sync)
4. token + cloudflare tunnel    -> resolve_token() / start_tunnel()
5. start bridge in background   -> start_bridge() / wait_health()
6. Ollama for Oris (optional)   -> ensure_ollama() / start_ollama() + tunnel
7. verify local + public health -> verify(), then print the READY box

Usage (in a Colab terminal, or any GPU VM):
    git clone <this repo> && cd wangp/colab
    python colab_runner.py                # foreground; Ctrl-C stops both
    python colab_runner.py --detach       # leave bridge+tunnel running, exit
    python colab_runner.py --token my-secret --port 8001
    python colab_runner.py --detach --antwan-url https://your-antwan.example
        # ^ fully automatic end to end: pushes READY values into Antwan + runs a tiny test job

Then copy the READY box values into Antwan Setup -> Credentials
(mode colab, URL, token), Save, and Test Colab bridge.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

WAN_GIT_URL = "https://github.com/deepbeepmeep/WanGP"
CLOUDFLARED_URL = ("https://github.com/cloudflare/cloudflared/releases/latest/"
                   "download/cloudflared-linux-amd64")
PLACEHOLDER_TOKEN = "change-me-to-a-long-secret"
OLLAMA_MODEL = "llama3.1"
OLLAMA_PORT = 11434
OLLAMA_INSTALL_URL = "https://ollama.com/install.sh"
_TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


# --------------------------------------------------------------------------- #
# Pure helpers (unit-tested in tests/test_colab_runner.py)
# --------------------------------------------------------------------------- #
def default_wan_root() -> str:
    return "/content/WanGP" if Path("/content").exists() else "./WanGP"


def clone_command(wan_root) -> list[str]:
    return ["git", "clone", "--depth", "1", WAN_GIT_URL, str(wan_root)]


def pip_commands(wan_root, python: str) -> list[list[str]]:
    return [
        [python, "-m", "pip", "install", "-q", "-r", str(Path(wan_root) / "requirements.txt")],
        [python, "-m", "pip", "install", "-q", "fastapi", "uvicorn", "python-multipart"],
    ]


def bridge_command(python: str, bridge_path, wan_root, port: int, data_dir=None) -> list[str]:
    cmd = [python, str(bridge_path), "--wan-root", str(wan_root), "--port", str(port)]
    if data_dir:
        cmd += ["--data-dir", str(data_dir)]
    return cmd


def ollama_pull_command(model: str = OLLAMA_MODEL) -> list[str]:
    return ["ollama", "pull", model]


def ollama_env() -> dict:
    return {**os.environ, "OLLAMA_HOST": f"127.0.0.1:{OLLAMA_PORT}"}


def credentials_payload(tunnel_url, token, ollama_url=None, ollama_model: str = OLLAMA_MODEL) -> dict:
    """Antwan /api/credentials body built from the tunnels this runner opened."""
    payload = {"mode": "colab", "colab_url": tunnel_url or "", "colab_token": token}
    if ollama_url:
        payload.update({
            "llm_base_url": ollama_url.rstrip("/") + "/v1",
            "llm_model": ollama_model,
            "llm_fallback_model": "",
        })
    return payload


def push_credentials(antwan_url: str, tunnel_url, token, ollama_url=None,
                     ollama_model: str = OLLAMA_MODEL) -> bool:
    """POST the READY values straight into Antwan (best effort, never fatal)."""
    body = json.dumps(credentials_payload(tunnel_url, token, ollama_url, ollama_model)).encode()
    req = urllib.request.Request(antwan_url.rstrip("/") + "/api/credentials", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            json.loads(resp.read().decode("utf-8", "replace"))
        print(f"Credentials pushed to {antwan_url} — Antwan is ready (mode colab).")
        return True
    except Exception as e:
        print(f"WARNING: could not push credentials to {antwan_url} ({e})"
              " — paste the READY box into Setup manually.")
        return False


def test_job_fields() -> list[tuple[str, str]]:
    """Tiny/fast job that proves the whole chain (Antwan -> bridge -> GPU -> back)."""
    return [("mode", "text_to_video"),
            ("prompt", "tiny end-to-end bridge test: a cat walking, slow push-in"),
            ("video_length", "24"), ("resolution", "640x360"),
            ("num_inference_steps", "8"), ("seed", "42")]


def _multipart_body(fields, boundary=None) -> tuple[bytes, str]:
    boundary = boundary or ("----wangp" + secrets.token_hex(12))
    chunks = [f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n"
              for k, v in fields]
    chunks.append(f"--{boundary}--\r\n")
    return "".join(chunks).encode(), boundary


def _get_json(url: str, timeout: float = 15) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def send_test_job(antwan_url: str) -> dict:
    body, boundary = _multipart_body(test_job_fields())
    req = urllib.request.Request(antwan_url.rstrip("/") + "/api/jobs", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def wait_for_job(antwan_url: str, job_id: str, timeout: float = 1200.0, interval: float = 10.0,
                 get_json=_get_json) -> dict:
    deadline = time.monotonic() + timeout
    last = ""
    while True:
        job = get_json(f"{antwan_url.rstrip('/')}/api/jobs/{job_id}")
        status = str(job.get("status") or "")
        if status != last:
            print(f"test job {str(job_id)[:8]}… -> {status} {job.get('progress', '')}% {job.get('stage') or ''}")
            last = status
        if status in {"succeeded", "failed", "cancelled"}:
            return job
        if time.monotonic() > deadline:
            raise RuntimeError(f"test job {job_id} still '{status}' after {timeout:.0f}s"
                               " — watch it in Antwan Jobs")
        time.sleep(interval)


def resolve_token(explicit: str | None = None, environ=None) -> str:
    """Explicit arg beats BRIDGE_TOKEN env; placeholder/empty gets generated
    (mirrors notebook cell 4's easy mode)."""
    environ = os.environ if environ is None else environ
    token = (explicit or "").strip() or (environ.get("BRIDGE_TOKEN", "") or "").strip()
    if not token or token == PLACEHOLDER_TOKEN:
        token = secrets.token_urlsafe(24)
    return token


def parse_tunnel_url(line: str) -> str | None:
    m = _TUNNEL_RE.search(line or "")
    return m.group(0) if m else None


def gpu_warnings(info: dict) -> list[str]:
    cap = info.get("capability")
    if info.get("cuda") and cap and cap[0] < 8:
        return ["WARNING: pre-Ampere GPU (e.g. T4) — WanGP falls back to FP16 and many",
                "models will be very slow or OOM. Prefer an L4/A100/H100 runtime if your tier allows."]
    return []


def pause_step(enabled: bool, message: str, input_fn=input) -> None:
    """--slow mode: stop between notebook steps so each stage can be read
    (and the website checked) before the next one runs."""
    if enabled:
        input_fn(f"{message}  [Enter to continue, Ctrl-C to stop] ")


def ready_box(url: str | None, token: str, gpu, ollama_url=None, ollama_model: str = OLLAMA_MODEL) -> str:
    lines = [
        "=" * 48,
        "READY — copy into Antwan Setup -> Credentials:",
        "Mode:  colab",
        "Colab bridge URL:   " + (url or "<tunnel not ready yet — see log output above>"),
        "Colab bridge token: " + token,
    ]
    if ollama_url:
        lines += [
            "LLM base URL (Ollama): " + ollama_url.rstrip("/") + "/v1",
            f"LLM model: {ollama_model}  (leave the API key blank)",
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
    req = urllib.request.Request(base.rstrip("/") + "/bridge/health",
                                 headers={"X-Bridge-Token": token})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def wait_health(base: str, token: str, timeout: float = 30.0, interval: float = 1.0,
                log_path=None) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        try:
            return health(base, token, timeout=3)
        except Exception:
            if time.monotonic() >= deadline:
                tail = ""
                if log_path and Path(log_path).exists():
                    tail = Path(log_path).read_text(errors="ignore")[-2000:]
                raise RuntimeError(
                    f"bridge did not answer at {base} — last log lines:\n{tail}") from None
            time.sleep(interval)


def check_gpu() -> dict:
    try:
        out = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=15)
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
    info = {"torch": torch.__version__, "cuda": cuda,
            "gpu": torch.cuda.get_device_name(0) if cuda else None,
            "capability": tuple(torch.cuda.get_device_capability()) if cuda else None}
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


def _pkill(pattern: str) -> None:
    if shutil.which("pkill"):
        subprocess.run(["pkill", "-f", pattern], capture_output=True)


def ensure_cloudflared(dest: str = "/usr/local/bin/cloudflared") -> str | None:
    found = shutil.which("cloudflared")
    if found:
        return found
    curl = shutil.which("curl")
    if not curl:
        return None
    subprocess.run([curl, "-sL", CLOUDFLARED_URL, "-o", dest], capture_output=True)
    subprocess.run(["chmod", "+x", dest], capture_output=True)
    return dest if Path(dest).exists() else None


def start_tunnel(port: int, wait_seconds: float = 60):
    """Cloudflare quick tunnel to the bridge port. Returns (proc, url|None)."""
    # only replace a tunnel to THIS port (the Ollama tunnel must not kill the bridge one)
    _pkill(f"cloudflared tunnel --url http://localhost:{port}")
    cloudflared = ensure_cloudflared()
    if not cloudflared:
        print("cloudflared did not install — alternative: an ngrok tunnel to "
              f"port {port} with your own ngrok authtoken, then paste that URL instead.")
        return None, None
    proc = subprocess.Popen([cloudflared, "tunnel", "--url", f"http://localhost:{port}"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    state: dict = {"url": None}
    ready = threading.Event()

    def _watch():
        assert proc.stdout is not None
        for line in proc.stdout:
            url = parse_tunnel_url(line)
            if url and not state["url"]:
                state["url"] = url
                print("\n>>> tunnel URL =", url, "\n")
                ready.set()

    threading.Thread(target=_watch, daemon=True, name="tunnel-watcher").start()
    ready.wait(timeout=wait_seconds)
    return proc, state["url"]


def start_bridge(bridge_path, wan_root, port: int, token: str, data_dir=None, log_path="bridge.log"):
    _pkill("wangp_colab_bridge.py")
    time.sleep(1)
    env = {**os.environ, "BRIDGE_TOKEN": token}
    log = open(log_path, "wb")
    proc = subprocess.Popen(
        bridge_command(sys.executable, bridge_path, wan_root, port, data_dir),
        stdout=log, stderr=subprocess.STDOUT, env=env)
    print(f"bridge pid: {proc.pid} (log: {log_path}) — waiting for it to answer…")
    return proc


def ensure_ollama(model: str = OLLAMA_MODEL) -> bool:
    """Install Ollama if needed and pull the chat model. Mirrors notebook cell 6."""
    if shutil.which("ollama") is None:
        print("Installing Ollama…")
        subprocess.run("apt-get update -qq && apt-get install -y -qq zstd", shell=True, capture_output=True)
        subprocess.run(f"curl -fsSL {OLLAMA_INSTALL_URL} | sh", shell=True, capture_output=True)
    if shutil.which("ollama") is None:
        print("Ollama did not install — Oris will use the built-in local planner (still fine).")
        return False
    print(f"Pulling {model} (first run downloads the model)…")
    subprocess.run(ollama_pull_command(model), check=False)
    return True


def start_ollama(log_path="ollama.log"):
    _pkill("ollama serve")
    time.sleep(1)
    log = open(log_path, "wb")
    proc = subprocess.Popen(["ollama", "serve"], stdout=log, stderr=subprocess.STDOUT, env=ollama_env())
    print(f"ollama pid: {proc.pid} (log: {log_path}) — waiting for it to answer…")
    for _ in range(30):
        time.sleep(1)
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{OLLAMA_PORT}/api/tags", timeout=3)
            print("ollama up")
            return proc
        except Exception:
            continue
    tail = Path(log_path).read_text(errors="ignore")[-2000:] if Path(log_path).exists() else ""
    print(f"ollama did not answer — last log lines:\n{tail}")
    return proc


def verify(port: int, token: str, tunnel_url: str | None) -> tuple[dict, dict | None]:
    local = health(f"http://localhost:{port}", token)
    print("local health:", local)
    if not local.get("wan_found"):
        raise RuntimeError(
            f"WanGP NOT found at {local.get('wan_root')} — re-run the clone/install step, then restart.")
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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="WanGP Colab bridge runner (notebook steps as code)")
    ap.add_argument("--wan-root", default=None, help="WanGP checkout (default /content/WanGP or ./WanGP)")
    ap.add_argument("--bridge", default=None, help="path to wangp_colab_bridge.py (default: next to this file)")
    ap.add_argument("--port", type=int, default=8001)
    ap.add_argument("--token", default=None, help="bridge token (default: BRIDGE_TOKEN env or generated)")
    ap.add_argument("--data-dir", default=None, help="bridge data dir (default: ./bridge_data)")
    ap.add_argument("--log", default="bridge.log", help="bridge log file")
    ap.add_argument("--skip-install", action="store_true", help="skip pip installs (still clones if missing)")
    ap.add_argument("--no-tunnel", action="store_true", help="skip the cloudflare tunnel (local/LAN only)")
    ap.add_argument("--detach", action="store_true", help="leave bridge+tunnel running and exit (like the notebook)")
    ap.add_argument("--slow", action="store_true", help="pause between steps so you can follow along stage by stage")
    ap.add_argument("--no-ollama", action="store_true", help="skip Ollama for Oris chat (local planner only)")
    ap.add_argument("--ollama-model", default=OLLAMA_MODEL, help="Ollama model for Oris chat (default llama3.1)")
    ap.add_argument("--antwan-url", default=None, help="if set, push the READY credentials into this Antwan server and run a tiny end-to-end test job")
    ap.add_argument("--no-test-job", action="store_true", help="with --antwan-url: push credentials only, skip the test job")
    args = ap.parse_args(argv)

    wan_root = args.wan_root or default_wan_root()
    bridge_path = Path(args.bridge) if args.bridge else Path(__file__).resolve().with_name("wangp_colab_bridge.py")
    if not bridge_path.exists():
        print(f"bridge file not found at {bridge_path} — keep colab_runner.py and "
              "wangp_colab_bridge.py together, or use WanGP_Colab.ipynb instead.", file=sys.stderr)
        return 2

    print("== 1) GPU ==")
    check_gpu()
    pause_step(args.slow, "Step 1/7 GPU check done.")
    print("== 2) WanGP + dependencies ==")
    ensure_wangp(wan_root, install=not args.skip_install)
    pause_step(args.slow, f"Step 2/7 WanGP ready at {wan_root}.")

    token = resolve_token(args.token)
    print("== 4) Tunnel ==")
    tunnel_proc, tunnel_url = (None, None) if args.no_tunnel else start_tunnel(args.port)
    pause_step(args.slow, f"Step 4/7 tunnel: {tunnel_url or 'local only (no tunnel)'}")

    print("== 5) Bridge ==")
    bridge_proc = start_bridge(bridge_path, wan_root, args.port, token, args.data_dir, args.log)
    local = wait_health(f"http://localhost:{args.port}", token, log_path=args.log)
    print("bridge up:", local)
    pause_step(args.slow, "Step 5/7 bridge up and answering health checks.")

    ollama_proc = None
    ollama_tunnel_proc = None
    ollama_tunnel_url = None
    if args.no_ollama:
        print("== 6) Ollama skipped (--no-ollama) — Oris uses the local planner ==")
    else:
        print("== 6) Ollama (Oris chat) ==")
        if ensure_ollama(args.ollama_model):
            ollama_proc = start_ollama()
            if not args.no_tunnel:
                ollama_tunnel_proc, ollama_tunnel_url = start_tunnel(OLLAMA_PORT)
        pause_step(args.slow, f"Step 6/7 Ollama: {ollama_tunnel_url or 'local only / skipped'}")

    print("== 7) Verify + READY ==")
    local, public = verify(args.port, token, tunnel_url)
    print("\n" + ready_box(tunnel_url, token, local.get("gpu"), ollama_url=ollama_tunnel_url, ollama_model=args.ollama_model))
    pause_step(args.slow, "Step 7/7 verified — READY box above. Open Antwan Setup and paste it in.")
    if not public and not args.no_tunnel:
        print("(tunnel check has not answered yet — wait a few seconds, then test in Antwan)")
    if args.antwan_url:
        pushed = push_credentials(args.antwan_url, tunnel_url, token, ollama_tunnel_url, args.ollama_model)
        if pushed and not args.no_test_job:
            try:
                job = send_test_job(args.antwan_url)
                print(f"END-TO-END test job queued: {job.get('id')} — waiting for the Colab GPU…")
                done = wait_for_job(args.antwan_url, job["id"])
                if done.get("status") == "succeeded":
                    print("END-TO-END OK — video generated via Colab and reachable in Antwan Jobs/Gallery.")
                else:
                    print(f"END-TO-END finished with status {done.get('status')}: "
                          f"{done.get('error') or 'see Antwan Jobs'}")
            except Exception as e:
                print(f"WARNING: end-to-end test job failed ({e}) — check Antwan Jobs / bridge health.")

    if args.detach:
        extra = ""
        if ollama_proc:
            extra += f", ollama pid {ollama_proc.pid}"
        if ollama_tunnel_proc:
            extra += f", ollama tunnel pid {ollama_tunnel_proc.pid}"
        print(f"Detached: bridge pid {bridge_proc.pid}"
              + (f", tunnel pid {tunnel_proc.pid}" if tunnel_proc else "") + extra + " still running.")
        return 0

    print("Running until Ctrl-C …")
    try:
        while True:
            time.sleep(1)
            if bridge_proc.poll() is not None:
                print(f"bridge exited (code {bridge_proc.returncode}) — see {args.log}")
                break
            if tunnel_proc is not None and tunnel_proc.poll() is not None:
                print(f"tunnel exited (code {tunnel_proc.returncode})")
                break
    except KeyboardInterrupt:
        print("\nStopping…")
    finally:
        for proc in (tunnel_proc, ollama_tunnel_proc, bridge_proc, ollama_proc):
            if proc is not None and proc.poll() is None:
                proc.terminate()
        for proc in (bridge_proc, ollama_proc, tunnel_proc, ollama_tunnel_proc):
            if proc is not None:
                try:
                    proc.wait(timeout=10)
                except Exception:
                    proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
