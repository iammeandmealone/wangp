# WanGP_Colab.ipynb — GENERATED from this file; do not edit the .ipynb by hand.
# Edit cells here, then rebuild:  python tools/build_notebook.py
# Format: percent cells — `# %%` starts a code cell, `# %% [markdown]` a markdown
# cell (markdown lines are commented with `# `). CI fails if the .ipynb drifts
# from this source (tests/test_notebook_source.py).

# %% [markdown]
# # WanGP Studio — Colab GPU bridge (easy mode)
#
# Runs **WanGP on a Colab GPU** for Antwan (`WANGP_MODE=colab`) via the bridge in this repo.
#
# ## Just do this
# 1. Runtime → **Change runtime type → GPU** (L4/A100/H100 if your tier allows; T4 works but is slow), then **Run all cells**.
# 2. When the **Verify** cell (8) prints the ✅ READY box, copy its two values. The optional cells after it can run later.
# 3. In Antwan: **Setup → Credentials** → mode **colab**, paste **URL** + **token**, **Save credentials**, then **Test Colab bridge** (it should show your GPU name).
# 4. Keep this session alive while generating. Done — jobs run here on the GPU.
#
# Optional **cell 6** also starts **Ollama (llama3.1)** in this runtime with its own tunnel — paste its `<url>/v1` as **LLM base URL** and `llama3.1` as **LLM model** in Antwan Credentials (no OpenAI key needed) so Oris chats with that local model.
# Optional **cell 7** installs **tela** (low-VRAM MiniMax-H3 engine) on supported GPUs (sm_86/sm_89/sm_120 release fatbins — not T4/A100) and can pull its weights; then set pipeline mode **tela** in Setup to generate with it in this runtime. See `docs/TELA.md`.
# Set `ANTWAN_URL` at the top of the final cell and it also pushes everything into Antwan + sends a tiny test job automatically — fully automatic, end to end.
#
# Notes: the token is auto-generated in cell 4 (edit it there first if you want your own). Re-running cells is safe — the old bridge/tunnel are replaced. The tunnel URL changes each run; re-copy from the final box.
#
# Tunnels are **Tailscale Funnel** only: cell 4 reads your `TAILSCALE_AUTHKEY` Colab secret (admin console → Settings → Keys) and funnels the bridge to `https://wangp-colab.<your-tailnet>.ts.net` — stable across re-runs, so it never needs re-copying. Funnel listens only on https ports 443/8443/10000, so Ollama (cell 6, `:8443`) and the hosted site (cell 9, `:10000`) share the same hostname on this one node. Funnel needs MagicDNS/HTTPS and the `funnel` node attribute enabled on your tailnet; if cell 4 prints NO TUNNEL, fix what it names and re-run it.
#
# **If a job fails, read its error in the website Jobs panel:**
# - `unreachable` → session stopped or tunnel URL changed (re-run cells 4–8, paste the new URL).
# - `HTTP 401` → token mismatch (re-copy from the final box).
# - `WanGP was not found` → cell 2 didn't finish.
#
# **Honest limits:** Colab disconnects idle sessions and caps session length; the tunnel URL changes per run; first jobs download model weights. Use it interactively within Colab's terms.
#
# **Headless alternative:** the same steps via the official [Colab CLI](https://github.com/googlecolab/google-colab-cli) (`colab new --gpu ...` + `colab exec`) or the official Colab API/MCP — same bridge protocol either way.
#
# **If a cell fails:** it prints a `Fix:` line with the next step. Do that, then run that cell again. You don't need to restart from the top.

# %%
# 1) Check the GPU this runtime got. Every problem is printed with its fix.
import subprocess
_smi = subprocess.run("nvidia-smi -L", shell=True, capture_output=True, text=True)
if _smi.returncode == 0:
    print(_smi.stdout.strip())
else:
    print("NO GPU VISIBLE. Fix: Runtime > Change runtime type > GPU, then reconnect and run all cells.")
try:
    import torch
except Exception as _e:
    torch = None
    print("torch is not importable yet (cell 2 installs it):", _e)
if torch is not None:
    _cuda = torch.cuda.is_available()
    print("torch:", torch.__version__, "| cuda:", _cuda,
          "| gpu:", torch.cuda.get_device_name(0) if _cuda else None)
    if not _cuda:
        print("WARNING: torch sees no GPU. Fix: Runtime > Change runtime type > GPU, reconnect, run all cells.")
    elif torch.cuda.get_device_capability()[0] < 8:
        print("WARNING: pre-Ampere GPU (e.g. T4). WanGP falls back to FP16; many models will be slow or run out of memory.")
        print("Prefer an L4/A100/H100 runtime if your tier allows.")

# %%
# 2) Get WanGP and its dependencies. Each download retries once. If a step
#    still fails, the message says what to do. Re-running this cell resumes.
import os, shutil, subprocess, sys
WAN_ROOT = "/content/WanGP"

def _run(cmd, what, tries=2):
    """Run a command, retry once, and print what failed. Returns True on success."""
    for n in range(1, tries + 1):
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True)
        if r.returncode == 0:
            return True
        print(f"  {what}: attempt {n}/{tries} failed:", (r.stderr or r.stdout or "").strip()[-300:])
    print(f"  FAILED: {what}")
    return False

ready = True
if not os.path.exists(WAN_ROOT + "/wgp.py"):
    shutil.rmtree(WAN_ROOT, ignore_errors=True)  # clear a half-finished clone
    ready = _run(["git", "clone", "--depth", "1", "https://github.com/deepbeepmeep/WanGP", WAN_ROOT], "clone WanGP")
if ready:
    ready = _run([sys.executable, "-m", "pip", "install", "-q", "-r", WAN_ROOT + "/requirements.txt"],
                 "install WanGP requirements")
if ready:
    ready = _run([sys.executable, "-m", "pip", "install", "-q", "fastapi", "uvicorn", "python-multipart"],
                 "install bridge packages")
if ready:
    try:
        import torch  # noqa: F401  (Colab preinstalls torch; WanGP's requirements do not include it)
    except Exception:
        ready = _run([sys.executable, "-m", "pip", "install", "-q", "torch"], "install torch")
if ready:
    print("WanGP ready at", WAN_ROOT)
else:
    print("SETUP INCOMPLETE. Usually a network hiccup. Fix: check the connection and run cell 2 again; it resumes.")

# %% [markdown]
# ### 3) Write the bridge
# Embedded copy of `colab/wangp_colab_bridge.py` from the repo (the magic must be the first line of its cell).
# %%
%%writefile /content/wangp_colab_bridge.py
"""WanGP Colab bridge — run this INSIDE a Google Colab GPU runtime.

It receives jobs from the WanGP Studio website (WANGP_MODE=colab), runs
WanGP's headless CLI (`wgp.py --process settings.json`) on the Colab GPU
one job at a time, and serves progress + finished outputs back over HTTP:

    POST /bridge/jobs                    multipart(settings JSON, files[]) -> {job_id}
    GET  /bridge/jobs/{id}               -> {status, progress, stage, error, outputs[]}
    POST /bridge/jobs/{id}/cancel
    GET  /bridge/jobs/{id}/outputs/{n}   -> file download
    GET  /bridge/health

Auth: if BRIDGE_TOKEN is set, every request needs header `X-Bridge-Token: <token>`
(the website sends it from WANGP_COLAB_TOKEN). Always set a token if the
bridge is reachable at a public URL.

Usage in Colab (see WanGP_Colab.ipynb in this folder for the notebook):
    BRIDGE_TOKEN=choose-a-secret python wangp_colab_bridge.py \
        --wan-root /content/WanGP --port 8001
then expose port 8001 with Tailscale Funnel (tailscale funnel --bg 8001) and put the public
URL + token into the website's WANGP_COLAB_URL / WANGP_COLAB_TOKEN.

Bounded inputs (defense in depth; the website side caps uploads too):
<=512 MB total and <=10 files per job (BRIDGE_MAX_UPLOAD_MB /
BRIDGE_MAX_FILES), media extensions only, <=32 active jobs
(BRIDGE_MAX_QUEUED; HTTP 429 beyond), settings JSON <=1,000,000 chars
(BRIDGE_MAX_SETTINGS_CHARS). Submit bodies are also refused pre-parse
(413) when Content-Length is missing or beyond those same budgets, so
an oversize/chunked body never spools to disk. Rejected submissions
leave no files behind.

Requires: fastapi, uvicorn, python-multipart (preinstalled in Colab images
or pip-install them). There is deliberately no simulate/fake mode — this
bridge only runs real WanGP (`--wan-root` must point at a WanGP checkout).
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".gif"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg"}
OUTPUT_EXTS = VIDEO_EXTS | IMAGE_EXTS | AUDIO_EXTS
PROGRESS_RE = re.compile(r"\[(\d+)\s*/\s*(\d+)\]")
SETTINGS_PATH_KEYS = (
    "image_start",
    "image_end",
    "video_guide",
    "video_guide2",
    "video_guide3",
    "video_source",
    "image_refs",
)


def _safe_name(name: str) -> str:
    name = Path(name).name
    return re.sub(r"[^A-Za-z0-9._-]", "_", name) or "file"


def _rewrite_settings_paths(settings: dict, in_dir: Path) -> dict:
    """Settings from the website carry input *basenames* (its server paths do
    not exist here). Point any media key at the uploaded copy when present."""

    def fix(value):
        if not isinstance(value, str) or not value:
            return value
        if Path(value).exists():
            return value
        cand = in_dir / Path(value).name
        return str(cand) if cand.exists() else value

    for key in SETTINGS_PATH_KEYS:
        if key in settings:
            v = settings[key]
            settings[key] = [fix(x) for x in v] if isinstance(v, list) else fix(v)
    return settings


def _proc_group_id(proc) -> int | None:
    """The process group of a start_new_session child (= its pid), or None
    where groups are unavailable. Retries briefly: setsid happens in the
    child between fork and exec, so an immediate getpgid can still return
    OUR group — signaling that would kill the bridge itself."""
    getpgid = getattr(os, "getpgid", None)
    if getpgid is None:
        return None
    deadline = time.monotonic() + 2
    while True:
        try:
            pgid = getpgid(proc.pid)
        except OSError:
            return None
        if pgid == proc.pid:
            return pgid
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.01)


def _signal_group(pgid: int | None, sig) -> None:
    if pgid is None:
        return
    try:
        os.killpg(pgid, sig)
    except OSError:
        pass  # group already gone (or not ours to signal)


def _stop_proc(proc, pgid: int | None = None) -> None:
    """Terminate a WanGP process GROUP and reap the leader (SIGTERM the
    group, SIGKILL whatever ignores it, then sweep stragglers), so a
    cancelled/timed-out job never leaves lingering wgp.py children
    holding the GPU. With pgid=None only the leader is signaled. Safe to
    call on an already-dead leader when pgid is known: it just sweeps."""
    if proc is None:
        return
    if proc.poll() is None:
        if pgid is not None:
            _signal_group(pgid, signal.SIGTERM)
        else:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=10)
        except Exception:
            if pgid is not None:
                _signal_group(pgid, signal.SIGKILL)
            else:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
    # Sweep group members that ignored SIGTERM or outlived the leader.
    _signal_group(pgid, signal.SIGKILL)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except (TypeError, ValueError):
        return default


def create_app(
    wan_root: str | None = None,
    data_dir: str | None = None,
    token: str | None = None,
    job_timeout_seconds: float | None = None,
    retention_seconds: float | None = None,
    max_upload_mb: float | None = None,
    max_files: int | None = None,
    max_queued: int | None = None,
    max_settings_chars: int | None = None,
) -> FastAPI:
    wan_root = Path(
        wan_root or os.environ.get("WANGP_ROOT") or "/content/WanGP"
        if Path("/content/WanGP").exists()
        else wan_root or os.environ.get("WANGP_ROOT") or "./WanGP"
    )
    data_dir = Path(data_dir or os.environ.get("BRIDGE_DATA_DIR") or "./bridge_data")
    data_dir.mkdir(parents=True, exist_ok=True)
    token = (token if token is not None else os.environ.get("BRIDGE_TOKEN", "")).strip()
    job_timeout = (
        float(job_timeout_seconds)
        if job_timeout_seconds is not None
        else float(os.environ.get("BRIDGE_JOB_TIMEOUT_SECONDS", "0") or 0)
    )
    retention = (
        float(retention_seconds)
        if retention_seconds is not None
        else float(os.environ.get("BRIDGE_RETENTION_SECONDS", "3600") or 0)
    )
    # Bounded inputs (defense in depth: the Antwan side already caps its
    # uploads, but the bridge is internet-facing via the Funnel tunnel).
    max_upload_bytes = (
        int(_env_float("BRIDGE_MAX_UPLOAD_MB", 512) * 1024 * 1024)
        if max_upload_mb is None
        else int(max_upload_mb * 1024 * 1024)
    )
    max_files = (
        _env_int("BRIDGE_MAX_FILES", 10) if max_files is None else int(max_files)
    )
    max_queued = (
        _env_int("BRIDGE_MAX_QUEUED", 32) if max_queued is None else int(max_queued)
    )
    max_settings_chars = (
        _env_int("BRIDGE_MAX_SETTINGS_CHARS", 1_000_000)
        if max_settings_chars is None
        else int(max_settings_chars)
    )

    app = FastAPI(title="WanGP Colab Bridge")

    # Pre-parse submit gate: Starlette spools the whole multipart body to
    # disk before the handler's streaming caps can run, so an oversize (or
    # chunked, length-less) body would land on disk first. Reject on
    # Content-Length instead — the website adapter always sends one
    # (urllib bytes body), and so does curl -F. The limit mirrors the
    # handler caps: upload budget + settings budget + multipart framing.
    submit_body_limit = max_upload_bytes + max_settings_chars + (1024 * 1024)

    class _SubmitBodyLimit:
        """ASGI gate: 413 before routing/parsing when a POST /bridge/jobs
        body has no (parseable) Content-Length or exceeds the submit caps."""

        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            if (
                scope.get("type") == "http"
                and scope.get("method") == "POST"
                and scope.get("path") == "/bridge/jobs"
            ):
                length = None
                for key, value in scope.get("headers") or []:
                    if key.lower() == b"content-length":
                        try:
                            length = int(value)
                        except ValueError:
                            length = None
                        break
                if length is None or length > submit_body_limit:
                    response = JSONResponse(
                        status_code=413,
                        content={
                            "detail": "submit body too large or missing "
                            "Content-Length (bridge upload limit)"
                        },
                    )
                    await response(scope, receive, send)
                    return
            await self.inner(scope, receive, send)

    app.add_middleware(_SubmitBodyLimit)
    jobs: dict[str, dict] = {}
    lock = threading.Lock()
    work_q: "queue.Queue[str]" = queue.Queue()
    worker_state = {"thread": None}

    # ------------------------------------------------------------------ util
    def check_auth(request: Request) -> None:
        if token and not hmac.compare_digest(
            request.headers.get("x-bridge-token", ""), token
        ):
            raise HTTPException(
                status_code=401, detail="Missing/invalid X-Bridge-Token"
            )

    def public(rec: dict) -> dict:
        return {
            "job_id": rec["id"],
            "status": rec["status"],
            "progress": rec["progress"],
            "stage": rec["stage"],
            "error": rec["error"],
            "outputs": list(rec["outputs"]),
        }

    def set_state(rec: dict, **kw) -> None:
        with lock:
            rec.update(kw)

    # ------------------------------------------------------------------ runners
    def run_wangp(rec: dict) -> None:
        wgp = wan_root / "wgp.py"
        if not wgp.exists():
            raise RuntimeError(
                f"WanGP not found at {wgp} — clone WanGP there or pass --wan-root"
            )
        cmd = [
            sys.executable,
            str(wgp),
            "--process",
            str(rec["settings_path"]),
            "--output-dir",
            str(rec["out_dir"]),
            "--verbose",
            "1",
        ]
        set_state(
            rec, status="running", progress=3, stage="Running WanGP on Colab GPU…"
        )
        proc = subprocess.Popen(
            cmd,
            cwd=str(wan_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            start_new_session=True,  # own process group: stop reaches children
        )
        pgid = _proc_group_id(proc)
        with lock:
            rec["proc"] = proc
        tail: deque[str] = deque(maxlen=30)
        assert proc.stdout is not None
        # Threaded reader: timeout/cancel are polled even if WanGP goes
        # silent (a plain for-line loop would block forever on a hang).
        line_q: queue.Queue = queue.Queue()

        def _reader() -> None:
            try:
                for _line in proc.stdout:
                    line_q.put(_line)
            finally:
                line_q.put(None)  # EOF sentinel

        threading.Thread(target=_reader, daemon=True, name="bridge-wgp-reader").start()
        started = time.monotonic()

        def _tail_text() -> str:
            return " | ".join(tail)[-800:]

        try:
            while True:
                if rec["cancel"].is_set():
                    _stop_proc(proc, pgid)
                    raise InterruptedError("cancelled")
                if job_timeout and time.monotonic() - started > job_timeout:
                    _stop_proc(proc, pgid)
                    raise RuntimeError(
                        f"WanGP timed out after {int(job_timeout)}s: {_tail_text()}"
                    )
                try:
                    line = line_q.get(timeout=0.2)
                except queue.Empty:
                    if proc.poll() is not None:
                        # Leader exited but a child still holds the stdout
                        # pipe open: EOF may never come — reap and sweep.
                        break
                    continue
                if line is None:
                    break
                tail.append(line.rstrip())
                m = PROGRESS_RE.search(line)
                if m and int(m.group(2)) > 0:
                    pct = max(3, min(97, int(int(m.group(1)) / int(m.group(2)) * 100)))
                    set_state(rec, progress=pct, stage=line.strip()[:160])
                elif line.strip():
                    set_state(rec, stage=line.strip()[:160])
            code = proc.wait()
        finally:
            with lock:
                rec["proc"] = None
            _stop_proc(proc, pgid)  # sweep any group stragglers (no-op if gone)
        if rec["cancel"].is_set():
            raise InterruptedError("cancelled")
        if code != 0:
            raise RuntimeError(f"WanGP exited with code {code}: {_tail_text()}")
        outputs = [
            p.name
            for p in sorted(rec["out_dir"].iterdir())
            if p.is_file() and p.suffix.lower() in OUTPUT_EXTS
        ]
        if not outputs:
            raise RuntimeError("WanGP finished but produced no output files")
        set_state(rec, outputs=outputs)

    def worker_loop() -> None:
        while True:
            job_id = work_q.get()
            with lock:
                rec = jobs.get(job_id)
            if rec is None:
                work_q.task_done()  # swept before it ran: don't leak the count
                continue
            try:
                run_wangp(rec)
                set_state(
                    rec,
                    status="succeeded",
                    progress=100,
                    stage="Done",
                    finished_at=time.time(),
                )
            except InterruptedError:
                set_state(
                    rec, status="cancelled", stage="Cancelled", finished_at=time.time()
                )
            except Exception as e:  # noqa: BLE001 - report to the submitter
                set_state(
                    rec,
                    status="failed",
                    stage="Failed",
                    error=str(e)[:1000],
                    finished_at=time.time(),
                )
            finally:
                work_q.task_done()

    def _sweep_finished() -> None:
        # Drop finished jobs (record + files) older than the retention window
        # so bridge_data doesn't grow forever on a Colab disk. The website
        # copies outputs locally right after success, so this is a backstop.
        if not retention:
            return
        now = time.time()
        with lock:
            stale = [
                rec
                for rec in jobs.values()
                if rec.get("finished_at") and now - rec["finished_at"] > retention
            ]
        for rec in stale:
            with lock:
                jobs.pop(rec["id"], None)
            shutil.rmtree(rec["in_dir"].parent, ignore_errors=True)

    def ensure_worker() -> None:
        t = worker_state["thread"]
        if t is None or not t.is_alive():
            t = threading.Thread(target=worker_loop, daemon=True, name="bridge-worker")
            t.start()
            worker_state["thread"] = t

    # ------------------------------------------------------------------ routes
    @app.get("/bridge/health")
    def health(request: Request):
        # Public on purpose: the website preflights with this to distinguish
        # "bridge down" vs "bridge up but WanGP missing" vs "token wrong"
        # (job endpoints still require the token). No secrets exposed; the
        # GPU name/cuda flag just help the owner confirm a good runtime.
        gpu, cuda = None, False
        try:
            import torch

            cuda = bool(torch.cuda.is_available())
            if cuda:
                gpu = torch.cuda.get_device_name(0)
        except Exception:
            pass
        return {
            "ok": True,
            "wan_found": (wan_root / "wgp.py").exists(),
            "wan_root": str(wan_root),
            "auth_required": bool(token),
            "gpu": gpu,
            "cuda": cuda,
            "jobs": len(jobs),
            "queue_depth": work_q.qsize(),
        }

    @app.post("/bridge/jobs", status_code=201)
    async def submit(
        request: Request,
        settings: str = Form(...),
        files: list[UploadFile] = File(default=[]),
    ):
        check_auth(request)
        _sweep_finished()
        if len(settings or "") > max_settings_chars:
            raise HTTPException(status_code=413, detail="settings payload too large")
        try:
            settings_dict = json.loads(settings)
            if not isinstance(settings_dict, dict):
                raise ValueError()
        except Exception:
            raise HTTPException(
                status_code=422, detail="settings must be a JSON object"
            )
        named = [f for f in (files or []) if f.filename]
        if len(named) > max_files:
            raise HTTPException(
                status_code=422,
                detail=f"too many files: {len(named)} (max {max_files})",
            )
        job_id = uuid.uuid4().hex
        job_dir = data_dir / "jobs" / job_id
        in_dir, out_dir = job_dir / "in", job_dir / "out"
        in_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        rec = {
            "id": job_id,
            "status": "queued",
            "progress": 0,
            "stage": "Queued on Colab GPU",
            "error": "",
            "outputs": [],
            "in_dir": in_dir,
            "out_dir": out_dir,
            "settings_path": job_dir / "settings.json",
            "settings": settings_dict,
            "cancel": threading.Event(),
            "proc": None,
            "finished_at": None,
        }
        # Reserve the queue slot atomically with registration (before any
        # file bytes are written), so concurrent submits can't overfill.
        with lock:
            active = sum(
                1 for r in jobs.values() if r["status"] in ("queued", "running")
            )
            if active >= max_queued:
                shutil.rmtree(job_dir, ignore_errors=True)
                raise HTTPException(
                    status_code=429,
                    detail=f"bridge queue full (max {max_queued} active jobs)",
                )
            jobs[job_id] = rec
        try:
            total = 0
            for f in named:
                ext = Path(f.filename).suffix.lower()
                if ext not in OUTPUT_EXTS:
                    raise HTTPException(
                        status_code=422,
                        detail=f"file type {ext!r} not allowed: {f.filename}",
                    )
                dest = in_dir / _safe_name(f.filename)
                n = 1
                while dest.exists():
                    dest = in_dir / f"{dest.stem}_{n}{dest.suffix}"
                    n += 1
                size = 0
                with dest.open("wb") as out:
                    while chunk := f.file.read(1024 * 1024):
                        size += len(chunk)
                        total += len(chunk)
                        if size > max_upload_bytes or total > max_upload_bytes:
                            dest.unlink(missing_ok=True)
                            raise HTTPException(
                                status_code=413,
                                detail=f"{f.filename} exceeds the {max_upload_bytes // (1024 * 1024)} MB upload limit",
                            )
                        out.write(chunk)
            settings_dict = _rewrite_settings_paths(settings_dict, in_dir)
            rec["settings_path"].write_text(
                json.dumps(settings_dict, indent=2), encoding="utf-8"
            )
        except Exception:
            with lock:
                jobs.pop(job_id, None)
            shutil.rmtree(job_dir, ignore_errors=True)
            raise
        ensure_worker()
        work_q.put(job_id)
        return {"job_id": job_id}

    @app.get("/bridge/jobs/{job_id}")
    def status(request: Request, job_id: str):
        check_auth(request)
        with lock:
            rec = jobs.get(job_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="job not found")
        return public(rec)

    @app.post("/bridge/jobs/{job_id}/cancel")
    def cancel(request: Request, job_id: str):
        check_auth(request)
        with lock:
            rec = jobs.get(job_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="job not found")
        rec["cancel"].set()
        with lock:
            proc = rec.get("proc")
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        return public(rec)

    @app.get("/bridge/jobs/{job_id}/outputs/{name}")
    def download(request: Request, job_id: str, name: str):
        check_auth(request)
        with lock:
            rec = jobs.get(job_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="job not found")
        safe = Path(name).name
        candidate = rec["out_dir"] / safe
        if safe != name or not candidate.is_file():
            raise HTTPException(status_code=404, detail="output not found")
        return FileResponse(candidate, filename=safe)

    return app


app = create_app()


def main() -> None:
    ap = argparse.ArgumentParser(
        description="WanGP Colab bridge (run inside a Colab GPU runtime)"
    )
    ap.add_argument(
        "--wan-root",
        default=None,
        help="WanGP checkout (default /content/WanGP or ./WanGP)",
    )
    ap.add_argument("--data-dir", default=None)
    ap.add_argument("--port", type=int, default=8001)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument(
        "--token",
        default=None,
        help="bridge token (default: BRIDGE_TOKEN env). Strongly recommended: "
        "the bridge is meant to sit behind the Tailscale Funnel.",
    )
    args = ap.parse_args()
    import uvicorn

    token = (
        args.token if args.token is not None else os.environ.get("BRIDGE_TOKEN", "")
    ).strip()
    if not token:
        print(
            "WARNING: starting WITHOUT a bridge token — anyone who can reach "
            "this port can submit jobs and download outputs. "
            "Pass --token or set BRIDGE_TOKEN.",
            file=sys.stderr,
        )
    uvicorn.run(
        create_app(wan_root=args.wan_root, data_dir=args.data_dir, token=token),
        host=args.host,
        port=args.port,
    )


if __name__ == "__main__":
    main()
# %%
# 4) Secret + public Tailscale Funnel tunnel.
#    EASY MODE: if you don't set your own TOKEN below, a strong one is
#    generated for you. Copy it from the final cell's READY box.
#    Requires a TAILSCALE_AUTHKEY Colab Secret (tailnet admin console ->
#    Settings -> Keys) and Funnel enabled on your tailnet (MagicDNS/HTTPS
#    + the funnel node attribute). Funnel listens only on https ports
#    443/8443/10000, so this one node funnels the bridge (443), Ollama
#    (8443) and the hosted site (10000) all at once.
import os, re, secrets, shutil, subprocess, time, urllib.request
TOKEN = "change-me-to-a-long-secret"   # <-- optional: your own secret
if TOKEN == "change-me-to-a-long-secret":
    TOKEN = secrets.token_urlsafe(24)
os.environ["BRIDGE_TOKEN"] = TOKEN
globals()["TOKEN"] = TOKEN
globals()["TUNNEL_URL"] = None
print("bridge token:", TOKEN)

def _healthy(base, path, pattern, wait=45, auth=None):
    """True when base+path answers with a body matching pattern: proof the tunnel reaches the real service. `auth` adds a Bearer token (for the Ollama gate)."""
    deadline, last = time.time() + wait, "no answer"
    while time.time() < deadline:
        try:
            hdrs = {"User-Agent": "wangp-colab-check"}
            if auth:
                hdrs["Authorization"] = "Bearer " + auth
            req = urllib.request.Request(base + path, headers=hdrs)
            body = urllib.request.urlopen(req, timeout=10).read(20000).decode("utf-8", "replace")
            if re.search(pattern, body):
                return True, body.strip()[:300]
            last = "answered, but not the expected service (reminder or password page?)"
        except Exception as e:
            last = str(e)[:120]
        time.sleep(3)
    return False, last

def _tailscale_authkey():
    """Auth key from Colab Secrets (name: TAILSCALE_AUTHKEY) or the environment. Never printed."""
    key = os.environ.get("TAILSCALE_AUTHKEY", "").strip()
    if not key:
        try:
            from google.colab import userdata
            key = (userdata.get("TAILSCALE_AUTHKEY") or "").strip()
        except Exception:
            key = ""
    return key

def _open_tailscale(port, https_port=443):
    """Public https:// URL through Tailscale Funnel for localhost:<port>, served
    on public https port <https_port> (443, 8443 or 10000 — the only ports
    Funnel listens on, so bridge/Ollama/site can share one node). Returns the
    URL, or None if it cannot be set up.
    tailscaled is started and logged in only if it is not already up, so later
    calls (Ollama, site) add their funnel mapping without disturbing earlier ones."""
    import json as _json
    key = _tailscale_authkey()
    if not key:
        print("  TAILSCALE_AUTHKEY is not set. Fix: create an auth key in the Tailscale admin "
              "console (Settings -> Keys) and save it as a Colab Secret named TAILSCALE_AUTHKEY (🔑 sidebar), then re-run cell 4.")
        return None
    if not shutil.which("tailscale"):
        r = subprocess.run("curl -fsSL https://tailscale.com/install.sh | sh", shell=True, capture_output=True, text=True)
        if r.returncode != 0 or not shutil.which("tailscale"):
            print("  Tailscale install failed:", (r.stderr or r.stdout).strip()[-200:])
            return None
    try:
        st = subprocess.run(["tailscale", "status"], capture_output=True, text=True, timeout=10)
        logged_in = st.returncode == 0 and "Logged out" not in (st.stdout + st.stderr)
    except Exception:
        logged_in = False
    if not logged_in:
        subprocess.run("pkill -x tailscaled || true", shell=True, capture_output=True)
        subprocess.Popen(["tailscaled", "--tun=userspace-networking", "--statedir=/content/tailscale-state"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(3)
        up = subprocess.run(["tailscale", "up", "--authkey=" + key, "--hostname=wangp-colab", "--reset"],
                            capture_output=True, text=True)
        if up.returncode != 0:
            print("  Tailscale login failed:", (up.stderr or up.stdout).strip()[-200:])
            return None
    cmd = ["tailscale", "funnel", "--bg"]
    if https_port != 443:
        cmd.append("--https=%d" % https_port)
    cmd.append(str(port))
    fn = subprocess.run(cmd, capture_output=True, text=True)
    if fn.returncode != 0:
        print("  Tailscale Funnel failed (is Funnel enabled for this tailnet? It needs MagicDNS/HTTPS "
              "and the funnel node attribute in your policy):", (fn.stderr or fn.stdout).strip()[-300:])
        return None
    try:
        st = _json.loads(subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True).stdout)
        url = "https://" + st["Self"]["DNSName"].rstrip(".")
        return url if https_port == 443 else "%s:%d" % (url, https_port)
    except Exception as e:
        print("  Tailscale status unreadable:", e)
        return None

# Funnel listens only on https 443/8443/10000 — one public port per service,
# all on the same wangp-colab hostname.
_FUNNEL_HTTPS_PORTS = {"TUNNEL_URL": 443, "OLLAMA_TUNNEL_URL": 8443, "ANTWAN_SITE_URL": 10000}

def _open_tunnel(port, key, check_path, check_re, auth=None):
    """Public https URL for localhost:<port>, through Tailscale Funnel only.
    The public https port depends on the service (see _FUNNEL_HTTPS_PORTS).
    Counts only if the URL really reaches the service (check_path must match
    check_re). Sets globals()[key] to the URL and returns True when verified."""
    https_port = _FUNNEL_HTTPS_PORTS.get(key, 443)
    globals()[key] = None
    url = _open_tailscale(port, https_port)
    if not url:
        return False
    print("Tailscale Funnel URL = %s" % url)
    ok, why = _healthy(url, check_path, check_re, auth=auth)
    if ok:
        globals()[key] = url
        print("Tailscale Funnel tunnel is up and verified.")
        print("  health (%s): %s" % (check_path, why))
        return True
    print("Tailscale Funnel gave a URL, but it did not work: %s. Check the service is running, then re-run this cell." % why)
    return False

if _open_tunnel(8001, "TUNNEL_URL", "/bridge/health", r'"ok"\s*:\s*true'):
    print("Bridge is reachable through the tunnel above.")
else:
    print("NO TUNNEL: Tailscale Funnel gave no verified URL. Fix: check the TAILSCALE_AUTHKEY secret and that Funnel is enabled on your tailnet, then run cell 4 again.")

# %%
# 5) Start the bridge in the BACKGROUND (keeps running while the session is
#    alive; re-running this cell safely replaces the previous bridge).
import json, os, py_compile, subprocess, sys, time, urllib.request
TOKEN = globals().get("TOKEN", "change-me-to-a-long-secret")
BRIDGE = "/content/wangp_colab_bridge.py"
problem = None
if not os.path.exists(BRIDGE):
    problem = "the bridge file is missing. Fix: run cell 3, then cell 5 again."
else:
    try:
        py_compile.compile(BRIDGE, doraise=True)
    except py_compile.PyCompileError as e:
        problem = f"the bridge file is damaged ({e.msg}). Fix: run cell 3, then cell 5 again."
if problem is None and not os.path.exists("/content/WanGP/wgp.py"):
    problem = "WanGP is not installed. Fix: run cell 2, then cell 5 again."

if problem:
    print("BRIDGE NOT STARTED:", problem)
else:
    subprocess.run("pkill -f '[p]ython.*wangp_colab_bridge[.]py' || true", shell=True, capture_output=True)
    time.sleep(1)
    env = {**os.environ, "BRIDGE_TOKEN": TOKEN}
    _log = open("/content/bridge.log", "wb")
    _proc = subprocess.Popen([sys.executable, BRIDGE, "--wan-root", "/content/WanGP", "--port", "8001"],
                             stdout=_log, stderr=subprocess.STDOUT, env=env)
    print("bridge pid:", _proc.pid, "— waiting for it to answer…")
    health = None
    for _try in range(30):
        time.sleep(1)
        if _proc.poll() is not None:
            break
        try:
            req = urllib.request.Request("http://localhost:8001/bridge/health",
                                         headers={"X-Bridge-Token": TOKEN})
            health = json.loads(urllib.request.urlopen(req, timeout=3).read().decode())
            print("bridge up:", health)
            break
        except Exception:
            continue
    if health is None:
        if _proc.poll() is not None:
            print("BRIDGE EXITED (code %s). Last log lines:" % _proc.returncode)
        else:
            print("BRIDGE DID NOT ANSWER after 30s. Last log lines:")
        print(open("/content/bridge.log").read()[-2000:])
        print("Fix: read the log above. Usually cell 2 did not finish or port 8001 is busy. Then run cell 5 again.")

# %% [markdown]
# ### 5b) Write the Ollama gate
# Embedded copy of `colab/ollama_gate.py`. Ollama has no auth, so the public tunnel only reaches this gate, which requires the token.
# %%
%%writefile /content/ollama_gate.py
"""Bearer-token gate in front of a local Ollama server.

Ollama has no authentication. Put this between a public tunnel (Tailscale
Funnel) and `ollama serve` so that only callers holding the token can reach
it: every request must send `Authorization: Bearer <token>`, otherwise 401.

    OLLAMA_GATE_TOKEN=... python ollama_gate.py --listen-port 11435 \
        --upstream http://127.0.0.1:11434

Notes:
- The token is compared in constant time and is never forwarded upstream.
- Responses stream through unchanged (Ollama streams NDJSON). Each response
  is close-delimited (HTTP/1.0 style), which every HTTP client accepts.
- Request bodies are capped (default 10 MB) so one caller can't exhaust RAM.
- Refuses to start without a token: an open gate is exactly what this avoids.
"""

from __future__ import annotations

import argparse
import hmac
import os
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_UPSTREAM = "http://127.0.0.1:11434"
DEFAULT_MAX_BODY = 10 * 1024 * 1024

# Hop-by-hop headers (RFC 7230 §6.1) must not be passed along.
_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


def token_ok(header_value: str | None, token: str) -> bool:
    """True only for `Bearer <token>` with the exact token (constant-time)."""
    if not token or not header_value:
        return False
    scheme, _, presented = header_value.partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(presented.strip().encode(), token.encode())


def make_handler(upstream: str, token: str, max_body: int = DEFAULT_MAX_BODY):
    upstream = upstream.rstrip("/")

    class GateHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"  # close-delimited responses: streaming-safe
        server_version = "ollama-gate"

        def log_message(self, fmt, *args):  # keep tunnel logs quiet
            return

        def _deny(self, code: int, message: str) -> None:
            body = message.encode()
            self.send_response(code)
            if code == 401:
                self.send_header("WWW-Authenticate", 'Bearer realm="ollama"')
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _forward(self) -> None:
            if not token_ok(self.headers.get("Authorization"), token):
                return self._deny(401, "unauthorized: send Authorization: Bearer <token>\n")

            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._deny(400, "bad Content-Length\n")
            if length < 0:
                return self._deny(400, "bad Content-Length\n")
            if length > max_body:
                return self._deny(413, "request body too large\n")
            body = self.rfile.read(length) if length else None

            headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower() not in _HOP_BY_HOP
                and k.lower() not in ("authorization", "host", "content-length")
            }
            req = urllib.request.Request(
                upstream + self.path, data=body, headers=headers, method=self.command
            )
            try:
                resp = urllib.request.urlopen(req, timeout=600)
                status, source = resp.status, resp
            except urllib.error.HTTPError as exc:  # upstream 4xx/5xx: pass through
                status, source = exc.code, exc
            except (urllib.error.URLError, OSError) as exc:
                return self._deny(502, f"ollama unreachable: {exc.__class__.__name__}\n")

            with source:
                self.send_response(status)
                for k, v in source.headers.items():
                    if k.lower() not in _HOP_BY_HOP and k.lower() != "content-length":
                        self.send_header(k, v)
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    while True:
                        chunk = source.read(8192)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()

        do_GET = do_POST = do_DELETE = do_HEAD = do_PUT = _forward

    return GateHandler


def build_server(listen_port: int, upstream: str, token: str, host: str = "0.0.0.0"):
    if not token:
        raise SystemExit("OLLAMA_GATE_TOKEN is empty: refusing to open an unauthenticated gate.")
    return ThreadingHTTPServer((host, listen_port), make_handler(upstream, token))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--listen-port", type=int, default=11435)
    parser.add_argument("--upstream", default=DEFAULT_UPSTREAM)
    parser.add_argument("--host", default="127.0.0.1", help="bind address (tunnel dials localhost)")
    args = parser.parse_args(argv)
    token = os.environ.get("OLLAMA_GATE_TOKEN", "").strip()
    server = build_server(args.listen_port, args.upstream, token, host=args.host)
    print(f"ollama gate on {args.host}:{args.listen_port} -> {args.upstream} (token required)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

# %%
# 6) OPTIONAL: Ollama for Oris chat (no OpenAI key needed). Runs a local LLM
#    (llama3.1) in this runtime and tunnels it. Problems here are not fatal:
#    Oris chat is model-only: with no model reachable it replies with setup
#    help (the site, bridge and forms still work). The first pull is about 5 GB.
import os, re, secrets, shutil, subprocess, sys, threading, time, urllib.request
globals()["OLLAMA_TUNNEL_URL"] = None
subprocess.run("pkill -f '^ollama serve' || true", shell=True, capture_output=True)

def _run(cmd, what, tries=2):
    """Run a command, retry once, and print what failed. Returns True on success."""
    for n in range(1, tries + 1):
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True)
        if r.returncode == 0:
            return True
        print(f"  {what}: attempt {n}/{tries} failed:", (r.stderr or r.stdout or "").strip()[-300:])
    print(f"  FAILED: {what}")
    return False

ollama_ok = shutil.which("ollama") is not None
if not ollama_ok:
    ollama_ok = _run("apt-get update -qq && apt-get install -y -qq zstd; curl -fsSL https://ollama.com/install.sh | sh",
                     "install Ollama") and shutil.which("ollama") is not None
env = {**os.environ, "OLLAMA_HOST": "127.0.0.1:11434"}
up = False
if ollama_ok:
    # The server must be running BEFORE `ollama pull` (pull talks to it).
    _olog = open("/content/ollama.log", "wb")
    _oproc = subprocess.Popen(["ollama", "serve"], stdout=_olog, stderr=subprocess.STDOUT, env=env)
    for _try in range(30):
        time.sleep(1)
        if _oproc.poll() is not None:
            break
        try:
            urllib.request.urlopen("http://localhost:11434/api/tags", timeout=3)
            up = True
            break
        except Exception:
            continue
    if not up:
        print("Ollama did not start. Last log lines:\n", open("/content/ollama.log").read()[-1500:])
    else:
        print("pulling llama3.1 (first run downloads the model, a few minutes)…")
        ollama_ok = _run(["ollama", "pull", "llama3.1"], "download llama3.1")

if not (ollama_ok and up):
    print("Oris chat needs this model: until it is reachable, chat replies with setup help (bridge + forms unaffected). Fix (optional): re-run cell 6 when the connection is back.")
elif "_open_tunnel" not in globals():
    print("Ollama is up inside this runtime, but the tunnel helper is missing. Fix (optional): run cell 4, then cell 6.")
else:
    # Ollama has no auth, so the public tunnel only ever reaches the gate (port 11435),
    # which requires this token. Antwan Setup gets the token as the LLM API key.
    OLLAMA_API_KEY = globals().get("OLLAMA_API_KEY") or secrets.token_urlsafe(24)
    globals()["OLLAMA_API_KEY"] = OLLAMA_API_KEY
    subprocess.run("pkill -f '[p]ython.*ollama_gate[.]py' || true", shell=True, capture_output=True)
    time.sleep(1)
    _glog = open("/content/ollama_gate.log", "wb")
    _gproc = subprocess.Popen([sys.executable, "/content/ollama_gate.py", "--listen-port", "11435",
                               "--upstream", "http://127.0.0.1:11434"],
                              stdout=_glog, stderr=subprocess.STDOUT,
                              env={**os.environ, "OLLAMA_GATE_TOKEN": OLLAMA_API_KEY})
    time.sleep(2)
    if _open_tunnel(11435, "OLLAMA_TUNNEL_URL", "/api/tags", r'"models"', auth=OLLAMA_API_KEY):
        print("Ollama is reachable through the tunnel above, behind the key printed in the READY box.")
    else:
        print("No Ollama tunnel. Oris chat will reply with setup help until a model is configured. Fix (optional): run cell 6 again.")

# %%
# 8) Verify locally AND through the public tunnel, then the READY box.
import json, time, urllib.request
TOKEN = globals().get("TOKEN", "change-me-to-a-long-secret")
TUNNEL_URL = globals().get("TUNNEL_URL")
OLLAMA_TUNNEL_URL = globals().get("OLLAMA_TUNNEL_URL")
ANTWAN_URL = ""  # optional: your Antwan server URL (e.g. https://8000-xxxx.e2b.app) — set it and the last step below runs itself

def _health(base):
    req = urllib.request.Request(base.rstrip("/") + "/bridge/health",
                                 headers={"X-Bridge-Token": TOKEN})
    return json.loads(urllib.request.urlopen(req, timeout=15).read().decode())

problems = []
local = None
try:
    local = _health("http://localhost:8001")
    print("local health: ", local)
    if not local.get("wan_found"):
        problems.append("WanGP was not found by the bridge. Fix: run cell 2, then cells 5 and 8.")
except Exception as e:
    problems.append(f"the bridge is not answering on port 8001 ({e}). Fix: run cell 5, then cell 8.")

public = None
if TUNNEL_URL:
    for _try in range(10):
        try:
            public = _health(TUNNEL_URL)
            break
        except Exception:
            time.sleep(3)
    if public:
        print("public (tunnel) health:", public)
    else:
        problems.append("the public tunnel does not answer yet. Fix: wait a few seconds and run cell 8; if it stays down, run cell 4.")
else:
    problems.append("no tunnel URL. Fix: run cell 4, then cell 8.")

if problems:
    print("\nNOT READY YET:")
    for p in problems:
        print("  - " + p)
else:
    print("\n" + "=" * 48)
    print("READY — copy into Antwan Setup -> Credentials:")
    print("Mode:  colab")
    print("Colab bridge URL:   " + TUNNEL_URL)
    print("Colab bridge token: " + TOKEN)
    print("LLM base URL (Ollama, optional): " + ((OLLAMA_TUNNEL_URL + "/v1") if OLLAMA_TUNNEL_URL else "<not running: Oris chat replies with setup help>"))
    print("LLM model: llama3.1")
    if OLLAMA_TUNNEL_URL:
        print("LLM API key: " + globals().get("OLLAMA_API_KEY", ""))
    print("Then Save -> Test Colab bridge (GPU: %s)." % local.get("gpu"))
    print("=" * 48)
    print("Keep this Colab session alive while generating.")
    if not OLLAMA_TUNNEL_URL:
        print("(Optional: run cell 6 for the local LLM, then run this cell again.)")

# --- optional last step, automated: push into Antwan + tiny test job ---
if ANTWAN_URL and problems:
    print("Not pushed to Antwan: fix the problems above first, then run this cell again.")
elif ANTWAN_URL:
    _payload = {"mode": "colab", "colab_url": TUNNEL_URL, "colab_token": TOKEN}
    if OLLAMA_TUNNEL_URL:
        _payload.update({"llm_base_url": OLLAMA_TUNNEL_URL + "/v1", "llm_model": "llama3.1",
                         "llm_fallback_model": "", "llm_api_key": globals().get("OLLAMA_API_KEY", "")})
    try:
        _req = urllib.request.Request(ANTWAN_URL.rstrip("/") + "/api/credentials",
                                      data=json.dumps(_payload).encode(),
                                      headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(_req, timeout=15).read()
        print("Credentials pushed into Antwan automatically.")
        _boundary = "----wangp" + TOKEN[:8]
        _fields = [("mode", "text_to_video"),
                   ("prompt", "tiny end-to-end bridge test: a cat walking, slow push-in"),
                   ("video_length", "24"), ("resolution", "640x360"),
                   ("num_inference_steps", "8"), ("seed", "42")]
        _body = "".join(f"--{_boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n"
                        for k, v in _fields) + f"--{_boundary}--\r\n"
        _req = urllib.request.Request(ANTWAN_URL.rstrip("/") + "/api/jobs", data=_body.encode(),
                                      headers={"Content-Type": f"multipart/form-data; boundary={_boundary}"},
                                      method="POST")
        _job = json.loads(urllib.request.urlopen(_req, timeout=30).read().decode())
        print("END-TO-END test job queued:", _job.get("id"), "— watch it in Antwan Jobs/Gallery.")
    except Exception as _e:
        print("WARNING: automatic Antwan push/test failed:", _e, "Fix: paste the READY box into Setup by hand.")
else:
    print("(Tip: set ANTWAN_URL at the top of this cell to your Antwan server URL and this cell pushes credentials + sends the test job automatically.)")

# %%
# 7) OPTIONAL (runs after READY, so it never delays it): tela — the low-VRAM MiniMax-H3 engine (alternative to the bridge).
#    Installs the release binary (sm_86/sm_89/sm_120 fatbins) and runs `tela doctor`.
#    On a T4 (sm_75) or A100 (sm_80) runtime it stops with instructions instead:
#    the release binary will not run there (source build only; see docs/TELA.md).
import shutil, subprocess

PULL_WEIGHTS = False   # <-- True also downloads the weights recipe (tens of GB, resumable)
TELA_FAMILY = "fl2va"  # or "ref2va"

def _run(cmd, what, tries=2):
    """Run a command, retry once, and print what failed. Returns True on success."""
    for n in range(1, tries + 1):
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True)
        if r.returncode == 0:
            return True
        print(f"  {what}: attempt {n}/{tries} failed:", (r.stderr or r.stdout or "").strip()[-300:])
    print(f"  FAILED: {what}")
    return False

def _gpu_capability():
    try:
        import torch
        if torch.cuda.is_available():
            return torch.cuda.get_device_capability()
    except Exception:
        pass
    r = subprocess.run("nvidia-smi --query-gpu=compute_cap --format=csv,noheader",
                       shell=True, capture_output=True, text=True)
    try:
        major, minor = r.stdout.strip().splitlines()[0].split(".")
        return int(major), int(minor)
    except Exception:
        return None

cap = _gpu_capability()
print("GPU compute capability:", cap)
if cap not in {(8, 6), (8, 9), (12, 0)}:
    print("tela's release binary needs sm_86/sm_89/sm_120 (RTX 30/40/50, L4, ...); this runtime "
          "reports %s (T4 = 7.5 and A100 = 8.0 are not supported by the release fatbin). "
          "Fix: keep using the WanGP bridge above, or build tela from source with "
          "-DCMAKE_CUDA_ARCHITECTURES=75 for Turing/T4 (see docs/TELA.md)." % (cap,))
else:
    tela = shutil.which("tela")
    if not tela:
        # Pinned to a commit, not "main", so upstream changes can't silently
        # change what runs here. The download must also match git's blob id
        # for that commit before it is executed. Bump both together to upgrade.
        import hashlib
        import urllib.request
        _TELA_INSTALL_URL = ("https://raw.githubusercontent.com/sfumato-ai/tela/"
                             "4d3d1c55779b0a8007c13522db038dd539e9a568/install.sh")
        _TELA_INSTALL_BLOB = "ac80605ae217d2bc1ac01cd13f8fb38fea2bd725"
        try:
            _body = urllib.request.urlopen(_TELA_INSTALL_URL, timeout=60).read()
            _blob = hashlib.sha1(b"blob %d\0" % len(_body) + _body).hexdigest()
        except Exception as _e:
            _body, _blob = b"", "download failed: %s" % _e
        if _blob == _TELA_INSTALL_BLOB:
            with open("/tmp/tela-install.sh", "wb") as _f:
                _f.write(_body)
            _run("sh /tmp/tela-install.sh", "install tela")
        else:
            print("tela installer did not match its pinned checksum (%s); not running it." % _blob)
        tela = shutil.which("tela")
    if not tela:
        print("tela install did not complete. Fix: check the connection and run cell 7 again "
              "(the installer also runs `tela doctor` and prints what it needs).")
    else:
        print("tela:", tela)
        _run([tela, "doctor"], "tela doctor")
        if PULL_WEIGHTS:
            print("pulling %s weights (tens of GB; resumable)..." % TELA_FAMILY)
            _run([tela, "pull", TELA_FAMILY, "--yes"], "pull tela weights")
        else:
            print("(weights not pulled: set PULL_WEIGHTS = True above and re-run to download them)")
        print("tela is ready. To generate with it instead of the bridge, set Pipeline mode = tela "
              "in Antwan Setup -> Credentials (this runtime hosts tela + weights), or run Antwan "
              "locally with WANGP_MODE=tela TELA_BIN=%s. MiniMax-H3 models only; see docs/TELA.md." % tela)

# %%
# 9) Optional: host the full Antwan Studio website + backend inside Colab.
#    Each step checks its result; finished steps are skipped on a re-run.
import json, os, re, secrets, shutil, subprocess, sys, threading, time, urllib.request

# OPTIONAL: paste new tunnel addresses here (no trailing /v1). Leave "" to use cells 5 and 6.
BRIDGE_URL_OVERRIDE = ""   # e.g. "https://wangp-colab.your-tailnet.ts.net"
OLLAMA_URL_OVERRIDE = ""   # e.g. "https://wangp-colab.your-tailnet.ts.net:8443"
BRIDGE_URL = BRIDGE_URL_OVERRIDE.strip() or globals().get("TUNNEL_URL") or ""
OLLAMA_URL = OLLAMA_URL_OVERRIDE.strip() or globals().get("OLLAMA_TUNNEL_URL") or ""

# The app runs in this same Colab runtime, so it reaches the bridge and Ollama directly on
# localhost (no tunnel needed). Tunnel addresses are only the fallback for other clients.
def _answers(url):
    try:
        urllib.request.urlopen(url, timeout=3).read(200)
        return True
    except Exception:
        return False

APP_BRIDGE = BRIDGE_URL_OVERRIDE.strip() or (
    "http://127.0.0.1:8001" if _answers("http://127.0.0.1:8001/bridge/health") else BRIDGE_URL)
APP_OLLAMA = OLLAMA_URL_OVERRIDE.strip() or (
    "http://127.0.0.1:11434" if _answers("http://127.0.0.1:11434/api/tags") else OLLAMA_URL)

def _run(cmd, what, tries=2):
    """Run a command, retry once, and print what failed. Returns True on success."""
    for n in range(1, tries + 1):
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True)
        if r.returncode == 0:
            return True
        print(f"  {what}: attempt {n}/{tries} failed:", (r.stderr or r.stdout or "").strip()[-300:])
    print(f"  FAILED: {what}")
    return False

ready = True
if not shutil.which("npm"):
    ready = _run("curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && apt-get install -y -qq nodejs",
                 "install Node.js")
ANTWAN_BRANCH = "arena/133b792d-wangp"  # branch carrying Tailscale + tela; point at main once merged
if ready and os.path.exists("wangp/.git"):
    # Refresh an existing checkout: re-running this cell must host the current
    # studio, not whatever an earlier clone left behind.
    _run(["git", "-C", "wangp", "fetch", "origin", ANTWAN_BRANCH], "fetch Antwan")
    _run(["git", "-C", "wangp", "checkout", ANTWAN_BRANCH], "checkout Antwan")
    ready = _run(["git", "-C", "wangp", "pull", "--ff-only"], "update Antwan")
elif ready and not os.path.exists("wangp/backend/app/main.py"):
    shutil.rmtree("wangp", ignore_errors=True)  # clear a half-finished clone
    ready = _run(["git", "clone", "https://github.com/iammeandmealone/wangp.git", "-b", ANTWAN_BRANCH, "wangp"],
                 "clone Antwan")
if ready:
    ready = _run(["pip", "-q", "install", "-c", "wangp/backend/constraints.txt", "-r", "wangp/backend/requirements.txt"],
                 "install Antwan packages")
if ready:
    ready = _run(["npm", "--prefix", "wangp/frontend", "install", "--silent"], "install web app packages")
if ready:
    ready = _run(["npm", "--prefix", "wangp/frontend", "run", "build"], "build the web app")

if not ready:
    print("ANTWAN NOT STARTED: a step above failed. Usually a network hiccup. Fix: run cell 9 again.")
else:
    subprocess.run("pkill -f '[u]vicorn app[.]main:app' || true", shell=True, capture_output=True)
    time.sleep(1)
    # Site password: anyone with the public link must enter it in Setup (API key). Set your own
    # by putting WANGP_API_KEY in the environment first, or let this cell create one.
    SITE_KEY = globals().get("WANGP_API_KEY") or secrets.token_urlsafe(24)
    globals()["WANGP_API_KEY"] = SITE_KEY
    print("Antwan site key (enter it in Setup as the API key):", SITE_KEY)
    env = os.environ.copy()
    env["WANGP_API_KEY"] = SITE_KEY
    env["WANGP_MODE"] = "colab"
    env["WANGP_COLAB_URL"] = APP_BRIDGE
    env["WANGP_COLAB_TOKEN"] = globals().get("TOKEN", "")
    if APP_OLLAMA:
        env["ORIS_LLM_BASE_URL"] = APP_OLLAMA.rstrip("/") + "/v1"
        if globals().get("OLLAMA_API_KEY"):
            env["ORIS_LLM_API_KEY"] = globals()["OLLAMA_API_KEY"]  # ignored by local Ollama, required via the gate
        env["ORIS_LLM_MODEL"] = "llama3.1"
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--app-dir", "wangp/backend",
         "--host", "0.0.0.0", "--port", "8000"],
        env=env, stdout=open("/content/antwan.log", "wb"), stderr=subprocess.STDOUT)
    time.sleep(3)
    if server.poll() is not None:
        print("ANTWAN NOT STARTED: the server exited (code %s). Last log lines:" % server.returncode)
        print(open("/content/antwan.log").read()[-1500:])
        print("Fix: check the log above, then run cell 9 again.")
    else:
        print("Antwan server is running on port 8000 inside Colab.")
        # save the bridge + LLM settings into Antwan (works with or without a public link)
        creds = {"mode": "colab", "colab_url": APP_BRIDGE,
                 "colab_token": globals().get("TOKEN", "")}
        if APP_OLLAMA:
            creds["llm_base_url"] = APP_OLLAMA.rstrip("/") + "/v1"
            creds["llm_model"] = "llama3.1"
            if globals().get("OLLAMA_API_KEY"):
                creds["llm_api_key"] = globals()["OLLAMA_API_KEY"]
        try:
            req = urllib.request.Request("http://127.0.0.1:8000/api/credentials",
                                         data=json.dumps(creds).encode(),
                                         headers={"Content-Type": "application/json", "X-API-Key": SITE_KEY}, method="POST")
            urllib.request.urlopen(req, timeout=10).read()
            print("UI credentials auto-saved via /api/credentials")
        except Exception as e:
            print("WARNING: could not auto-save credentials:", e, "Fix: enter them in Setup by hand.")

        globals()["ANTWAN_SITE_URL"] = None
        if "_open_tunnel" not in globals():
            print("No public link: run cell 4 first (it sets up Tailscale Funnel with your TAILSCALE_AUTHKEY secret). Antwan is still running in Colab.")
        elif _open_tunnel(8000, "ANTWAN_SITE_URL", "/", r"<"):
            print("ANTWAN LIVE AT:", globals()["ANTWAN_SITE_URL"])
            # one copy-ready block: paste the link and key into Setup
            print("=" * 48)
            print("SITE LINK:", globals()["ANTWAN_SITE_URL"])
            print("API KEY  :", globals().get("SITE_KEY", ""))
            print("=" * 48)
        else:
            print("No public link: Tailscale Funnel could not verify the site tunnel. Fix: check the TAILSCALE_AUTHKEY secret / Funnel enablement, then re-run cells 4 and 9. Antwan is still running in Colab.")
