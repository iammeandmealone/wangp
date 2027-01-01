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
