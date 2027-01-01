"""Antwan backend (WanGP Studio): upload -> queue -> WanGP pipeline -> result.

Run:  uvicorn app.main:app --host 0.0.0.0 --port 8000   (from backend/)
"""

from __future__ import annotations

import asyncio
import threading
import hashlib
import time
import json
import mimetypes
import re
import shutil
import traceback
import uuid
import zipfile
from pathlib import Path

from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from . import (
    access,
    config,
    credentials,
    db,
    diskguard,
    llm,
    media_check,
    oris,
    ratelimit,
    pipeline_bundle,
    presets,
)

# Website-entered credentials (data/credentials.json) override env defaults.
credentials.apply_saved_credentials()

antwan = oris  # compat alias (app name; app.antwan/app.agent shims too)
agent = oris  # compat alias
from .models_catalog import DEFAULT_MODELS  # noqa: E402
from .pipeline import (  # noqa: E402
    PipelineError,
    tela_info,
    validate_settings_with_wangp,
    wangp_checkout_info,
)
from .nodes import scheduler_alive, start_scheduler, stop_scheduler  # noqa: E402
from .queue_worker import (  # noqa: E402
    request_cancel,
    start_worker,
    stop_worker,
    worker_alive,
    workers_alive,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DIST_DIR = _REPO_ROOT / "frontend" / "dist"
# Production: serve the built Ant Design (Vite) bundle if present;
# otherwise fall back to the frontend/ source dir (dev via `npm run dev`).
FRONTEND_DIR = (
    _DIST_DIR if (_DIST_DIR / "index.html").exists() else (_REPO_ROOT / "frontend")
)


_ZIP_TMP_MAX_AGE_SECONDS = 600


def _sweep_zip_tmp(max_age: int = _ZIP_TMP_MAX_AGE_SECONDS) -> int:
    """Delete zip archives left behind by downloads that never finished (a
    dropped connection skips the response's cleanup task). Only files older
    than max_age are removed, so an in-flight download is never touched."""
    zip_dir = config.OUTPUT_DIR / "zip_tmp"
    if not zip_dir.is_dir():
        return 0
    cutoff = time.time() - max_age
    removed = 0
    for path in zip_dir.glob("*.zip"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            pass
    return removed


@asynccontextmanager
async def lifespan(_app: FastAPI):
    config.ensure_dirs()
    # Startup bookkeeping must never block serving: if the worker pool or
    # the scheduler fails to start (e.g. a locked DB at boot), degrade
    # visibly — /api/health reports worker/scheduler liveness — instead of
    # refusing to start the app at all.
    for _start in (start_worker, start_scheduler):
        try:
            _start()
        except Exception:
            traceback.print_exc()
    try:
        db.fail_interrupted_runs()
    except Exception:  # never block startup on bookkeeping
        pass
    try:
        _sweep_zip_tmp()
    except Exception:  # best-effort housekeeping
        pass
    try:
        pipeline_bundle.sweep_leftovers()
    except Exception:  # a killed install must not block startup
        pass
    try:
        yield
    finally:
        stop_scheduler()
        stop_worker()


app = FastAPI(title="Antwan", version="1.0.0", lifespan=lifespan)

from . import errors as _errors  # noqa: E402

_errors.install(app)


# Access control lives in access.ApiKeyGate (one middleware for every /api/*
# route), so no handler has to remember its own key check.
app.add_middleware(access.ApiKeyGate)

# Browser-side hardening. Registered AFTER the gate, so it is outermost and the
# headers are on 401s, 413s and error responses too — a response that reaches
# the browser without them is exactly the one where they matter.
#
# Deliberately no `default-src`/`script-src`: the SPA is styled by AntD at
# runtime (inline <style>), so a strict CSP has to be written and measured
# against the real build, not guessed here. What is here cannot break the app:
# nosniff stops the media routes from being re-sniffed as HTML, and the referrer
# policy keeps studio URLs (which can carry job ids) out of third-party logs.
# Framing is left to the TLS proxy (see docs/DEPLOY.md) so the studio still
# works in an embedding preview.
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def _security_headers() -> dict:
    """Headers for every response, including 401/413/error ones.

    Read per request (not captured at import) so WANGP_CSP can be changed — and
    so tests can monkeypatch it.
    """
    headers = dict(_SECURITY_HEADERS)
    csp = (config.CSP or "").strip()
    if csp and csp.lower() not in {"off", "0", "false", "none"}:
        headers["Content-Security-Policy"] = csp
    return headers


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in _security_headers().items():
        response.headers.setdefault(name, value)
    return response


@app.post("/api/session")
def open_media_session(request: Request):
    """Exchange the studio key (X-API-Key header, enforced by the middleware)
    for the HttpOnly cookie that lets browser media URLs load."""
    response = Response(status_code=204)
    access.set_session_cookie(response, request)
    return response


# --- shared job-form handling (create job + WanGP dry-run validate) -------- #
JOB_MODES = {"text_to_video", "image_to_video", "video_recreate"}  # video-only product
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
_VIDEO_SUFFIXES = (".mp4", ".mov", ".webm", ".mkv", ".avi")


def _form_files(files, *named) -> list:
    """The web form sends start_image / end_image / ref_video; the API also takes a generic
    `files` list. Both end up in one list, so every mode's upload is seen."""
    return [
        f
        for f in [*(files or []), *named]
        if f is not None and getattr(f, "filename", "")
    ]


def _validated_extra_settings(
    mode: str, prompt: str, files, settings_raw: str, negative_prompt: str = ""
) -> dict:
    """Validate the shared job-form fields; return the parsed settings dict."""
    if mode not in JOB_MODES:
        raise HTTPException(422, f"Unknown mode {mode!r}")
    if len(prompt or "") > 8000 or len(negative_prompt or "") > 8000:
        raise HTTPException(
            422, "prompt/negative_prompt is too long (max 8000 characters)"
        )
    if len(settings_raw or "") > 1_000_000:
        raise HTTPException(413, "settings is too large (max 1000000 characters)")
    if mode != "text_to_video" and not prompt.strip() and not files:
        raise HTTPException(422, "Provide a prompt and/or a reference file")
    try:
        extra = json.loads(settings_raw or "{}")
        if not isinstance(extra, dict):
            raise ValueError()
    except Exception:
        raise HTTPException(422, "settings must be a JSON object")
    return extra


# Typo guards for the numeric knobs. WanGP accepts whatever it is given, so a
# bad value (resolution "832×480", 0 steps, video_length 81_000) used to become
# a failed GPU job discovered minutes later instead of a 422 now. Oris's
# preflight already applies these lower bounds; this is the API's copy so the
# form, the dry-run validate endpoint and the queue agree.
MAX_RESOLUTION_SIDE = 8192
MAX_VIDEO_LENGTH = 4096
MAX_INFERENCE_STEPS = 500
MAX_SEED = 2**32 - 1
_RESOLUTION_RE = re.compile(r"^(\d{1,4})x(\d{1,4})$")


def _validated_job_params(
    *, resolution: str, video_length: int, num_inference_steps: int, seed: int
) -> dict:
    """Validate + normalise a job's numeric parameters (HTTP 422 on bad input)."""
    text = str(resolution or "").strip().lower().replace(" ", "")
    match = _RESOLUTION_RE.match(text)
    if not match:
        raise HTTPException(
            422, f"resolution must look like '832x480' (got {resolution!r})"
        )
    width, height = int(match.group(1)), int(match.group(2))
    if not (
        16 <= width <= MAX_RESOLUTION_SIDE and 16 <= height <= MAX_RESOLUTION_SIDE
    ):
        raise HTTPException(
            422,
            f"resolution sides must be between 16 and {MAX_RESOLUTION_SIDE} "
            f"(got {resolution!r})",
        )
    if not 1 <= video_length <= MAX_VIDEO_LENGTH:
        raise HTTPException(
            422,
            f"video_length must be 1-{MAX_VIDEO_LENGTH} frames (got {video_length})",
        )
    if not 1 <= num_inference_steps <= MAX_INFERENCE_STEPS:
        raise HTTPException(
            422,
            f"num_inference_steps must be 1-{MAX_INFERENCE_STEPS} "
            f"(got {num_inference_steps})",
        )
    if not -1 <= seed <= MAX_SEED:
        raise HTTPException(
            422, f"seed must be -1 (random) or 0-{MAX_SEED} (got {seed})"
        )
    return {
        "resolution": f"{width}x{height}",
        "video_length": int(video_length),
        "num_inference_steps": int(num_inference_steps),
        "seed": int(seed),
    }


async def _stream_save_uploads(
    files, dest_dir: Path, *, max_files: int | None, total_cap_bytes: int, dedupe: bool
) -> list[Path]:
    """Stream uploads into dest_dir with extension allowlist + per-file and
    total size caps (+ optional file-count cap). Names are sanitized and
    optionally deduped. The first bytes must match the extension (see
    media_check): a "video" that is really an HTML page or a playlist is
    refused here, not by a render failing later. On ANY failure, everything
    this call already saved is removed — rejected uploads never leave partial
    files behind."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    named = [f for f in (files or []) if f.filename]
    if max_files is not None and len(named) > max_files:
        raise HTTPException(422, f"too many files: {len(named)} (max {max_files})")
    mb = total_cap_bytes // (1024 * 1024)
    saved: list[Path] = []
    heads: list[tuple[Path, str, bytes, str]] = []
    total = 0
    try:
        for f in named:
            ext = Path(f.filename).suffix.lower()
            if ext not in config.ALLOWED_EXTENSIONS:
                raise HTTPException(422, f"File type {ext!r} not allowed: {f.filename}")
            dest = dest_dir / _safe_name(f.filename)
            if dedupe and dest.exists():
                dest = dest_dir / f"{uuid.uuid4().hex[:6]}_{_safe_name(f.filename)}"
            size = 0
            head = b""
            with dest.open("wb") as out:
                while chunk := await f.read(1024 * 1024):
                    if len(head) < media_check.HEAD_BYTES:
                        head += chunk[: media_check.HEAD_BYTES - len(head)]
                    size += len(chunk)
                    total += len(chunk)
                    if size > total_cap_bytes or total > total_cap_bytes:
                        dest.unlink(missing_ok=True)
                        raise HTTPException(413, f"{f.filename} exceeds {mb} MB")
                    out.write(chunk)
            saved.append(dest)
            heads.append((dest, ext, head, f.filename))
        # Size limits are decided while streaming (413 is the honest answer for
        # "too big"); content is checked once every file is in, so a too-large
        # upload is never reported as a content problem.
        for dest, ext, head, name in heads:
            if media_check.head_matches(head, ext):
                continue
            kind = media_check.label(ext)
            article = "an" if kind == "audio" else "a"
            raise HTTPException(
                422,
                f"{name} is not {article} {kind} file: its content does not "
                f"match {ext}. Rename it if the file really is {article} {kind}.",
            )
    except Exception:
        for saved_path in saved:
            saved_path.unlink(missing_ok=True)
        raise
    return saved


async def _save_form_uploads(files, dest_dir: Path) -> list[Path]:
    """Save multipart job uploads: safe/deduped names, extension allowlist,
    per-file cap = total cap = MAX_UPLOAD_MB, at most MAX_JOB_UPLOAD_FILES
    files, and no partial saves left behind on failure."""
    return await _stream_save_uploads(
        files,
        dest_dir,
        max_files=config.MAX_JOB_UPLOAD_FILES,
        total_cap_bytes=config.MAX_UPLOAD_MB * 1024 * 1024,
        dedupe=True,
    )


def _require_mode_files(mode: str, saved: list[Path]) -> None:
    """Modes that cannot run without an uploaded start frame / reference video."""
    if mode == "image_to_video" and not any(
        p.name.lower().endswith(_IMAGE_SUFFIXES) for p in saved
    ):
        raise HTTPException(422, "image_to_video needs an image upload (start frame)")
    if mode == "video_recreate" and not any(
        p.name.lower().endswith(_VIDEO_SUFFIXES) for p in saved
    ):
        raise HTTPException(422, "video_recreate needs a reference video upload")


@app.get("/api/health")
def health(
    request: Request, x_instance_id: str | None = Header(default="default")
):
    """Liveness probe + studio diagnostics.

    Public: ``ok``/``auth_required``/``instance_id`` — enough for a monitor, a
    load balancer or the UI's "do I need a key?" check. Everything else (server
    paths, the LLM base URL and its last error, queue counts, limits) is served
    only to a caller the access gate accepted, so an anonymous probe cannot map
    the deployment.
    """
    clean_instance = _instance_scope(x_instance_id)
    public = {
        "ok": True,
        "auth_required": bool(config.API_KEY),
        "instance_id": clean_instance,
        "app": {"name": "Antwan", "model": "Oris"},
    }
    if not access.request_authenticated(request):
        return public
    oris_info = {
        "name": oris.AGENT_NAME,
        "reference": "Antwan's own model — native implementation (backend/app/oris.py)",
        "workflow": oris.WORKFLOW,
        **oris.llm_configured(),
        "planner": oris.MODEL.planner_label(),
        "tools": [t["name"] for t in oris.TOOL_DEFS],
    }
    return {
        **public,
        "mode": config.WANGP_MODE,
        "wangp_root": str(config.WANGP_ROOT),
        "wangp_found": (config.WANGP_ROOT / "wgp.py").exists(),
        "tela": tela_info(),
        "auth_required": bool(config.API_KEY),
        "queue": {
            "worker_alive": worker_alive(),
            "workers": config.WORKERS,
            "workers_alive": workers_alive(),
            # Scoped like the job list: a header-less probe asking /api/jobs
            # sees `default`, so the counts must describe the same workspace
            # instead of every instance on the box.
            "counts": db.status_counts(clean_instance),
        },
        "scheduler_alive": scheduler_alive(),
        "disk": {
            "free_mb": diskguard.free_bytes(config.DATA_DIR) // (1024 * 1024),
            "min_free_mb": config.MIN_FREE_DISK_MB,
            "low": diskguard.shortfall(
                config.DATA_DIR, config.MIN_FREE_DISK_MB * 1024 * 1024
            )
            > 0,
        },
        # The client validates uploads and message lengths with these instead
        # of hardcoding its own copies (they are env-overridable server-side).
        "limits": {
            "max_upload_mb": config.MAX_UPLOAD_MB,
            "max_job_files": config.MAX_JOB_UPLOAD_FILES,
            "max_agent_files": config.MAX_AGENT_UPLOAD_FILES,
            "max_message_chars": config.MAX_MESSAGE_CHARS,
            "max_context_chars": config.MAX_CONTEXT_CHARS,
        },
        "model": oris_info,
        "oris": oris_info,
        "antwan": oris_info,  # alias (app name; the agent was briefly called Antwan)
        "agent": oris_info,  # backward-compat alias (pre-Oris clients)
    }


@app.get("/api/presets")
def get_presets(mode: str | None = None):
    return {"presets": presets.list_presets(mode)}


@app.get("/api/models")
def models():
    return {
        "models": DEFAULT_MODELS,
        "note": "model_type is free text — copy it from WanGP Export Settings",
    }


@app.get("/api/wangp")
def wangp_info():
    """Status of the downloaded WanGP checkout this website works against."""
    return wangp_checkout_info()


@app.post("/api/wangp/validate")
async def wangp_validate(
    prompt: str = Form(""),
    negative_prompt: str = Form(""),
    mode: str = Form("text_to_video"),
    model_type: str = Form(""),
    resolution: str = Form("832x480"),
    video_length: int = Form(81),
    num_inference_steps: int = Form(30),
    seed: int = Form(-1),
    settings: str = Form("{}"),
    files: list[UploadFile] = File(default=[]),
    start_image: UploadFile | None = File(default=None),
    end_image: UploadFile | None = File(default=None),
    ref_video: UploadFile | None = File(default=None),
    x_api_key: str | None = Header(default=None),
):
    """Build WanGP settings from these fields/files and dry-run them through
    the REAL downloaded WanGP (`wgp.py --process … --dry-run --offline`).

    Validation only: no job is queued and no generation/downloads happen.
    """
    files = _form_files(files, start_image, end_image, ref_video)
    extra = _validated_extra_settings(mode, prompt, files, settings, negative_prompt)

    work = config.OUTPUT_DIR / "wangp_validation_uploads" / uuid.uuid4().hex
    try:
        saved = await _save_form_uploads(files, work)
        _require_mode_files(mode, saved)

        job = {
            "mode": mode,
            "prompt": prompt,
            "negative_prompt": negative_prompt,
            "model_type": model_type,
            "settings": extra,
            **_validated_job_params(
                resolution=resolution,
                video_length=video_length,
                num_inference_steps=num_inference_steps,
                seed=seed,
            ),
        }
        try:
            return await asyncio.to_thread(validate_settings_with_wangp, job, saved)
        except PipelineError as e:
            raise HTTPException(400, detail=str(e))
    finally:
        shutil.rmtree(work, ignore_errors=True)


@app.get("/api/credentials")
def credentials_status(x_api_key: str | None = Header(default=None)):
    """Secret-free status of the website-entered credentials (see credentials.py).

    Key-gated like the write routes: the status discloses the bridge URL
    and LLM configuration, which is infra detail a keyless caller (the
    studio's own client sends X-API-Key once entered) should not receive.
    """
    return credentials.status()


@app.post("/api/credentials")
def credentials_save(
    payload: dict = Body(default={}), x_api_key: str | None = Header(default=None)
):
    """Save Colab/LLM credentials from the website panel; applied immediately.

    Password fields left empty keep the saved secret; set a clear_* flag to
    remove one. Secrets are stored server-side only and never returned.
    """
    try:
        return credentials.save_credentials(payload or {})
    except ValueError as e:
        raise HTTPException(422, detail=str(e))


@app.post("/api/credentials/test-colab")
def credentials_test_colab(x_api_key: str | None = Header(default=None)):
    """Probe the saved Colab bridge health endpoint (no secrets returned)."""
    return credentials.test_colab_bridge()


@app.post("/api/pipeline-bundle/install")
def pipeline_bundle_install(
    payload: dict = Body(default={}), x_api_key: str | None = Header(default=None)
):
    """Single-button pipeline install: start (single-flight, background)
    download + verify + extract of the pipeline bundle zip into
    DATA_DIR/pipeline-bundle/. Body: {"url": optional override} — falls back
    to the server PIPELINE_BUNDLE_URL env. Poll /status for completion; when
    succeeded, run the returned install_command on the GPU machine."""
    return pipeline_bundle.start_install((payload or {}).get("url") or None)


@app.get("/api/pipeline-bundle/status")
def pipeline_bundle_status(x_api_key: str | None = Header(default=None)):
    """Current pipeline-bundle install state (idle/running/succeeded/failed)."""
    return pipeline_bundle.get_status()


@app.post("/api/credentials/test-llm")
def credentials_test_llm(x_api_key: str | None = Header(default=None)):
    """Send one tiny request to the configured LLM (OpenAI or Ollama) and report
    whether it answered. Never returns the API key."""
    return llm.ping()


def _instance_scope(x_instance_id: str | None) -> str:
    """The studio "instance" (a UI partition, not a security boundary).

    One rule for jobs and flows alike: a request without the header belongs to
    ``default``. It used to mean "every instance" for job listings, which made
    a header-less client see other workspaces and made job creation land in
    ``default`` regardless of the instance the UI was showing.
    """
    return (
        "".join(ch for ch in (x_instance_id or "") if ch.isalnum() or ch in "_-")
        or "default"
    )


def _require_disk_space(purpose: str = "this") -> None:
    """507 when the data volume is below the configured reserve."""
    missing = diskguard.shortfall(config.DATA_DIR, config.MIN_FREE_DISK_MB * 1024 * 1024)
    if missing <= 0:
        return
    have = diskguard.free_bytes(config.DATA_DIR) // (1024 * 1024)
    raise HTTPException(
        507,
        f"not enough space on the studio's disk for {purpose}: {have} MB free, "
        f"need at least {config.MIN_FREE_DISK_MB} MB. Delete old jobs to free it.",
    )


def _rate_limit(scope: str, limit: int, instance: str) -> None:
    """429 (with Retry-After) when this studio has spent its allowance.

    Only the routes that cost real money call this: chat messages (several LLM
    round-trips and GPU jobs each) and job creation. A rejected request does no
    work, so a runaway retry loop cannot drain a budget.
    """
    wait = ratelimit.check(f"{scope}:{instance}", limit)
    if wait <= 0:
        return
    raise HTTPException(
        429,
        f"too many {scope.replace('_', '-')} requests for this studio: "
        f"try again in {int(wait) + 1}s",
        headers={"Retry-After": str(int(wait) + 1)},
    )


def _public_job(job: dict) -> dict:
    """Strip absolute server paths; expose basenames only."""
    out = {k: v for k, v in job.items() if k not in {"inputs", "outputs"}}
    out["input_names"] = [Path(p).name for p in job.get("inputs", [])]
    # Only files that still exist: a deleted output must not show as a broken card.
    out["output_names"] = [
        Path(p).name for p in job.get("outputs", []) if Path(p).is_file()
    ]
    return out


def _safe_name(name: str) -> str:
    name = Path(name).name
    return re.sub(r"[^A-Za-z0-9._-]", "_", name) or "file"


@app.post("/api/jobs", status_code=201)
async def create_job(
    prompt: str = Form(""),
    negative_prompt: str = Form(""),
    mode: str = Form("text_to_video"),
    model_type: str = Form(""),
    resolution: str = Form("832x480"),
    video_length: int = Form(81),
    num_inference_steps: int = Form(30),
    seed: int = Form(-1),
    settings: str = Form("{}"),  # advanced passthrough JSON (model-specific keys)
    files: list[UploadFile] = File(default=[]),
    start_image: UploadFile | None = File(default=None),
    end_image: UploadFile | None = File(default=None),
    ref_video: UploadFile | None = File(default=None),
    x_api_key: str | None = Header(default=None),
    x_instance_id: str | None = Header(default=None),
):
    files = _form_files(files, start_image, end_image, ref_video)
    instance = _instance_scope(x_instance_id)
    # Budget and space checks before any upload is written: a rejected request
    # must not leave files behind, and a retry loop must not fill the GPU queue.
    _rate_limit("job", config.JOB_RATE_LIMIT, instance)
    _require_disk_space("this job")
    extra = _validated_extra_settings(mode, prompt, files, settings, negative_prompt)

    # Stage uploads first and create the job row only once they validate:
    # previously the row was queued BEFORE saving, so a rejected upload
    # (413/422) left an orphaned queued job the worker would still run.
    staging = config.OUTPUT_DIR / "job_uploads_staging" / uuid.uuid4().hex
    job: dict = {}
    moved: list[Path] = []
    try:
        saved = await _save_form_uploads(files, staging)
        _require_mode_files(mode, saved)
        job = db.create_job(
            instance_id=instance,
            mode=mode,
            prompt=prompt,
            negative_prompt=negative_prompt,
            model_type=model_type,
            settings=extra,
            **_validated_job_params(
                resolution=resolution,
                video_length=video_length,
                num_inference_steps=num_inference_steps,
                seed=seed,
            ),
        )
        dest_dir = db.job_dir(job["id"])
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            for src in saved:
                dest = dest_dir / src.name
                shutil.move(str(src), str(dest))
                moved.append(dest)
            db.update_job(job["id"], inputs=[str(p) for p in moved])
        except Exception:
            db.delete_job(job["id"])
            shutil.rmtree(dest_dir, ignore_errors=True)
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    row = db.get_job(job["id"]) or {
        **job,
        "inputs": [str(p) for p in moved],
        "outputs": [],
    }
    return _public_job(row)


@app.get("/api/jobs")
def list_jobs(limit: int = 100, x_instance_id: str | None = Header(default=None)):
    # Only expose basenames for outputs/inputs in list view + a playable URL.
    return {
        "jobs": [
            _public_job(j)
            for j in db.list_jobs(
                limit=max(1, min(limit, 500)),
                instance_id=_instance_scope(x_instance_id),
            )
        ]
    }


@app.get("/api/jobs/stream")
async def stream_jobs(
    request: Request, x_instance_id: str | None = Header(default=None)
):
    """Live job feed (Server-Sent Events): the same public rows as
    GET /api/jobs, pushed whenever anything changes (1 Hz DB poll).

    The studio uses this for live progress/stage and completion alerts;
    the regular poller stays as the fallback when a proxy blocks SSE.
    """
    inst = _instance_scope(x_instance_id)

    async def events():
        last_sig = None
        while True:
            # End the generator when the browser goes away. Cancelling the task
            # is up to the server, and not every server (or test client) does
            # it: an orphaned generator keeps polling sqlite for a client that
            # is gone, and a stranded one holds the event loop open at shutdown.
            if await request.is_disconnected():
                return
            try:
                # db is synchronous sqlite: run it on a thread, or every
                # connected client stalls /api/health, uploads and chat once a
                # second (this generator runs on the event loop).
                rows = [
                    _public_job(j)
                    for j in await asyncio.to_thread(db.list_jobs, 200, inst)
                ]
                payload = json.dumps(rows, separators=(",", ":"), sort_keys=True)
                sig = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                if sig != last_sig:
                    last_sig = sig
                    yield f"data: {payload}\n\n"
            except Exception:
                # A transient DB error must not kill the stream.
                yield ": keep-alive\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return _public_job(job)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str, x_api_key: str | None = Header(default=None)):
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    if job["status"] == "queued" and db.cancel_queued_job(job_id):
        pass  # cancelled before any worker claimed it
    else:
        # Re-read once: a worker may have claimed it between our read and the
        # conditional cancel, and the row may have been deleted since (deleting
        # a job you just cancelled is a normal thing for a client to do) — that
        # used to be an IndexError/TypeError 500.
        fresh = db.get_job(job_id)
        if fresh is None:
            raise HTTPException(404, "job not found")
        if fresh["status"] == "running":
            request_cancel(job_id)
            db.update_job(job_id, stage="Cancelling...")
    final = db.get_job(job_id)
    if final is None:
        raise HTTPException(404, "job not found")
    return _public_job(final)


@app.post("/api/jobs/{job_id}/retry", status_code=201)
def retry_job(job_id: str, x_api_key: str | None = Header(default=None)):
    old = db.get_job(job_id)
    if not old:
        raise HTTPException(404, "job not found")
    # Copy uploads into the new job dir so the retry is self-contained.
    new = db.create_job(
        # A retry belongs to the same workspace as the job it retries: without
        # this the copy was stamped "default" and vanished from the instance
        # the user was looking at.
        instance_id=old.get("instance_id") or "default",
        mode=old["mode"],
        prompt=old["prompt"],
        negative_prompt=old["negative_prompt"],
        model_type=old["model_type"],
        resolution=old["resolution"],
        video_length=old["video_length"],
        num_inference_steps=old["num_inference_steps"],
        seed=old["seed"],
        settings=old.get("settings") or {},
    )
    dest_dir = db.job_dir(new["id"])
    dest_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    try:
        for p in old.get("inputs", []):
            src = Path(p)
            if src.exists():
                dst = dest_dir / src.name
                shutil.copyfile(src, dst)
                copied.append(str(dst))
    except OSError:
        db.delete_job(new["id"])
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise HTTPException(500, "could not copy the original job's inputs")
    if old.get("inputs") and not copied:
        # Original uploads are gone; retrying would silently run a different
        # (input-less) job than the one the user asked to retry.
        db.delete_job(new["id"])
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise HTTPException(422, "the original job's input files no longer exist")
    db.update_job(new["id"], inputs=copied)
    return _public_job(db.get_job(new["id"]))


@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: str, x_api_key: str | None = Header(default=None)):
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    if job["status"] == "running":
        raise HTTPException(409, "cancel the job first")
    shutil.rmtree(db.job_dir(job_id), ignore_errors=True)
    shutil.rmtree(db.job_output_dir(job_id), ignore_errors=True)
    db.delete_job(job_id)
    return Response(status_code=204)  # a 204 must have no body


@app.get("/api/jobs/{job_id}/files/{filename}")
def serve_file(job_id: str, filename: str):
    """Serve an input/output file (range requests handled by FileResponse)."""
    # job_id comes straight from the URL: without a format check, ".." would
    # resolve the base dirs onto DATA_DIR itself (credentials.json lives there).
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        raise HTTPException(404, "file not found")
    name = Path(filename).name  # strips any ../ traversal
    for base in (db.job_output_dir(job_id), db.job_dir(job_id)):
        candidate = (base / name).resolve()
        if candidate.is_file() and candidate.parent == base.resolve():
            media = mimetypes.guess_type(name)[0] or "application/octet-stream"
            return FileResponse(candidate, media_type=media, filename=name)
    raise HTTPException(404, "file not found")


# A gallery ZIP is built on disk before it is served, so it is bounded: without
# a cap a full gallery of 4K renders fills the disk (and the temp file outlives
# a client that hangs up mid-download).
MAX_ZIP_ENTRIES = 400
MAX_ZIP_BYTES = 8 * 1024**3  # 8 GiB of inputs


def _zip_response(
    entries,
    filename: str,
    extra_headers: dict | None = None,
    max_entries: int | None = None,
    max_bytes: int | None = None,
) -> FileResponse:
    """Zip (path, arcname) entries into a temp file and stream it back.
    The previous BytesIO approach buffered the entire archive in RAM —
    with big outputs that could be gigabytes. The temp file is deleted
    once the response has been sent."""
    entries = list(entries)
    max_entries = MAX_ZIP_ENTRIES if max_entries is None else max_entries
    max_bytes = MAX_ZIP_BYTES if max_bytes is None else max_bytes
    if len(entries) > max_entries:
        raise HTTPException(
            413,
            f"that selection has {len(entries)} files — the studio zips at most "
            f"{max_entries} at a time. Download a smaller selection.",
        )
    total = 0
    for fp, _arcname in entries:
        try:
            total += Path(fp).stat().st_size
        except OSError:
            continue
        if total > max_bytes:
            raise HTTPException(
                413,
                f"that selection is larger than the {max_bytes // 1024**3} GiB "
                "zip limit. Download a smaller selection.",
            )
    _sweep_zip_tmp()  # don't stack yesterday's abandoned archives
    zip_dir = config.OUTPUT_DIR / "zip_tmp"
    zip_dir.mkdir(parents=True, exist_ok=True)
    tmp = zip_dir / f"{uuid.uuid4().hex}.zip"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for fp, arcname in entries:
            zf.write(fp, arcname=arcname)
    return FileResponse(
        tmp,
        media_type="application/zip",
        filename=filename,
        headers=dict(extra_headers or {}),
        background=BackgroundTask(lambda p=tmp: p.unlink(missing_ok=True)),
    )


@app.get("/api/gallery/download-all")
def download_gallery_all(
    instance: str | None = None,
    x_instance_id: str | None = Header(default=None),
):
    """Download a gallery's outputs as one ZIP (job-prefixed arcnames).

    Scoped to the studio instance when one is named (the header the app sends,
    or ``?instance=`` for a plain `<a download>` link, which cannot set
    headers). No instance named = the whole studio, which is what the bare link
    has always done.
    """
    scope = _instance_scope(instance or x_instance_id) if (instance or x_instance_id) else None
    entries = []
    for job in db.list_jobs(1000, instance_id=scope):
        for raw in job.get("outputs") or []:
            fp = Path(raw)
            if fp.is_file():
                entries.append((fp, f"{job['id'][:8]}/{fp.name}"))
    if not entries:
        raise HTTPException(404, "no outputs yet")
    return _zip_response(entries, "antwan-gallery.zip")


@app.post("/api/gallery/download-selected")
def download_gallery_selected(payload: dict = Body(...)):
    """ZIP only the requested existing job outputs (validated server-side)."""
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        raise HTTPException(400, "items must be a non-empty list")
    if len(items) > 200:
        raise HTTPException(400, "too many items (max 200)")
    entries = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            raise HTTPException(400, "each item needs job_id and name")
        job_id = str(item.get("job_id") or "")
        name = Path(str(item.get("name") or "")).name
        if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id) or not name:
            raise HTTPException(400, "each item needs a valid job_id and name")
        if (job_id, name) in seen:
            continue
        seen.add((job_id, name))
        job = db.get_job(job_id)
        if not job:
            continue
        outputs = {Path(raw).name: Path(raw) for raw in (job.get("outputs") or [])}
        fp = outputs.get(name)
        if fp is not None and fp.is_file():
            entries.append((fp, f"{job_id[:8]}/{name}"))
    if not entries:
        raise HTTPException(404, "no selected outputs found")
    return _zip_response(
        entries, "antwan-gallery-selected.zip", {"X-Selected-Count": str(len(entries))}
    )


@app.get("/api/jobs/{job_id}/download-all")
def download_all(job_id: str):
    """Download every output file of a job as one ZIP."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):  # same guard as serve_file
        raise HTTPException(404, "job not found")
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    out_dir = db.job_output_dir(job_id)
    files = (
        [p for p in sorted(out_dir.iterdir()) if p.is_file()]
        if out_dir.exists()
        else []
    )
    if not files:
        raise HTTPException(404, "no output files for this job")
    return _zip_response([(p, p.name) for p in files], f"antwan-{job_id[:8]}.zip")


# --------------------------------------------------------------------------
# Oris — Antwan's model (backend/app/oris.py)
# --------------------------------------------------------------------------
@app.get("/api/antwan/tools")
@app.get("/api/oris/tools")
@app.get("/api/agent/tools")
def agent_tools():
    identity = {
        "name": oris.AGENT_NAME,
        "app": "Antwan",
        "reference": "Antwan's own model — native implementation (backend/app/oris.py)",
        "workflow": oris.WORKFLOW,
    }
    return {
        "model": identity,
        "agent": identity,
        "tools": oris.TOOL_DEFS,
        "templates": oris.TEMPLATES,
        "named_templates": oris.NAMED_TEMPLATES,
        "planner": oris.MODEL.planner_label(),
    }


@app.get("/api/antwan/templates")
@app.get("/api/oris/templates")
@app.get("/api/agent/templates")
def agent_templates():
    """Named model templates (same catalog Oris chat uses) for UI pickers."""
    return {"templates": oris.NAMED_TEMPLATES}


@app.get("/api/antwan/sessions")
@app.get("/api/oris/sessions")
@app.get("/api/agent/sessions")
def agent_list_sessions():
    return {"sessions": agent.list_sessions()}


@app.post("/api/antwan/sessions", status_code=201)
@app.post("/api/oris/sessions", status_code=201)
@app.post("/api/agent/sessions", status_code=201)
def agent_create_session(
    payload: dict | None = None, x_api_key: str | None = Header(default=None)
):
    return agent.create_session(title=(payload or {}).get("title", ""))


@app.get("/api/antwan/sessions/{session_id}")
@app.get("/api/oris/sessions/{session_id}")
@app.get("/api/agent/sessions/{session_id}")
def agent_get_session(session_id: str):
    session = agent.get_session(session_id)
    if not session:
        raise HTTPException(404, "session not found")
    return session


@app.delete("/api/antwan/sessions/{session_id}", status_code=204)
@app.delete("/api/oris/sessions/{session_id}", status_code=204)
@app.delete("/api/agent/sessions/{session_id}", status_code=204)
def agent_delete_session(session_id: str, x_api_key: str | None = Header(default=None)):
    if not agent.get_session(session_id):
        raise HTTPException(404, "session not found")
    agent.delete_session(session_id)
    return Response(status_code=204)  # a 204 must have no body


async def _save_agent_uploads(session_id: str, files) -> list[Path]:
    """Persist chat attachments (shared by one-shot + streaming endpoints).
    Per-request bounds: at most MAX_AGENT_UPLOAD_FILES files and
    MAX_UPLOAD_MB of total bytes per message. A failure part-way removes
    everything this request already saved, so rejected uploads never
    orphan files in the session upload dir."""
    return await _stream_save_uploads(
        files,
        oris.oris_upload_dir(session_id),
        max_files=config.MAX_AGENT_UPLOAD_FILES,
        total_cap_bytes=config.MAX_UPLOAD_MB * 1024 * 1024,
        dedupe=True,
    )


@app.post("/api/antwan/sessions/{session_id}/messages")
@app.post("/api/oris/sessions/{session_id}/messages")
@app.post("/api/agent/sessions/{session_id}/messages")
async def agent_send_message(
    session_id: str,
    message: str = Form(""),
    context: str = Form("{}"),
    files: list[UploadFile] = File(default=[]),
    x_api_key: str | None = Header(default=None),
    x_instance_id: str | None = Header(default=None),
):
    if not agent.get_session(session_id):
        raise HTTPException(404, "session not found")
    _rate_limit("chat", config.CHAT_RATE_LIMIT, _instance_scope(x_instance_id))
    if not message.strip() and not files:
        raise HTTPException(422, "message is empty")
    if len(message) > config.MAX_MESSAGE_CHARS:
        raise HTTPException(
            422, f"message is too long (max {config.MAX_MESSAGE_CHARS} characters)"
        )
    if len(context or "") > config.MAX_CONTEXT_CHARS:
        raise HTTPException(
            413, f"context is too large (max {config.MAX_CONTEXT_CHARS} characters)"
        )
    try:
        ctx = json.loads(context or "{}")
        if not isinstance(ctx, dict):
            raise ValueError()
    except Exception:
        raise HTTPException(422, "context must be a JSON object")
    attachments = await _save_agent_uploads(session_id, files)
    try:
        # handle_message blocks for whole chats (LLM calls, agent turns):
        # it must never run on the event loop (the streaming twin already
        # threads it) or /api/health, polling and SSE freeze behind it.
        return await asyncio.to_thread(
            oris.handle_message, session_id, message, attachments, ctx
        )
    except KeyError:
        raise HTTPException(404, "session not found")


@app.post("/api/antwan/sessions/{session_id}/messages/stream")
@app.post("/api/oris/sessions/{session_id}/messages/stream")
@app.post("/api/agent/sessions/{session_id}/messages/stream")
async def agent_send_message_stream(
    session_id: str,
    message: str = Form(""),
    context: str = Form("{}"),
    files: list[UploadFile] = File(default=[]),
    x_api_key: str | None = Header(default=None),
    x_instance_id: str | None = Header(default=None),
):
    """Streaming twin of agent_send_message: SSE `data:` frames as Oris works —
    {"type": "thought"|"tool"|"final"|"done"|"error", ...}. The blocking chat
    runs in a thread; its events bridge back via call_soon_threadsafe."""
    if not agent.get_session(session_id):
        raise HTTPException(404, "session not found")
    _rate_limit("chat", config.CHAT_RATE_LIMIT, _instance_scope(x_instance_id))
    if not message.strip() and not files:
        raise HTTPException(422, "message is empty")
    if len(message) > config.MAX_MESSAGE_CHARS:
        raise HTTPException(
            422, f"message is too long (max {config.MAX_MESSAGE_CHARS} characters)"
        )
    if len(context or "") > config.MAX_CONTEXT_CHARS:
        raise HTTPException(
            413, f"context is too large (max {config.MAX_CONTEXT_CHARS} characters)"
        )
    try:
        ctx = json.loads(context or "{}")
        if not isinstance(ctx, dict):
            raise ValueError()
    except Exception:
        raise HTTPException(422, "context must be a JSON object")
    attachments = await _save_agent_uploads(session_id, files)

    cancel_event = (
        threading.Event()
    )  # set on disconnect/stop; loop checks between turns

    async def gen():
        q: asyncio.Queue = asyncio.Queue()
        running_loop = asyncio.get_running_loop()

        def emit(ev):
            running_loop.call_soon_threadsafe(q.put_nowait, ev)

        async def run():
            try:
                out = await asyncio.to_thread(
                    oris.handle_message,
                    session_id,
                    message,
                    attachments,
                    ctx,
                    emit,
                    cancel_event,
                )
                emit(
                    {
                        "type": "done",
                        "planner": out["planner"],
                        "steps": out["steps"],
                        "user_message": out["user_message"],
                        "assistant_message": out["assistant_message"],
                    }
                )
            except Exception as exc:  # surface failures, never hang the stream
                emit({"type": "error", "message": str(exc)[:300]})
            finally:
                emit(None)  # same thread-safe path as events: arrives last, in order

        task = asyncio.create_task(run())
        try:
            while True:
                ev = await q.get()
                if ev is None:
                    break
                yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
        finally:
            cancel_event.set()
            task.cancel()

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- Antwan Nodes: block graphs (Scratch-style) ------------------------------ #
@app.get("/api/nodes/kinds")
def nodes_kinds():
    from . import nodes

    return {"kinds": nodes.KINDS, "max_blocks": nodes.MAX_BLOCKS}


@app.post("/api/nodes/check")
def nodes_check(
    payload: dict = Body(...), x_api_key: str | None = Header(default=None)
):
    from . import nodes

    return nodes.check(payload.get("blocks") or [])


def _public_graph(graph: dict | None) -> dict | None:
    if graph is None:
        return None
    from . import nodes

    return {**graph, "next_run_at": nodes.next_run_for_graph(graph)}


@app.get("/api/nodes/graphs")
def nodes_list(
    x_instance_id: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
):
    return {
        "graphs": [
            _public_graph(g) for g in db.list_graphs(_instance_scope(x_instance_id))
        ]
    }


@app.post("/api/nodes/graphs", status_code=201)
def nodes_save(
    payload: dict = Body(...),
    x_instance_id: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
):
    """Save a graph. Drafts with errors are allowed; running them is not."""
    from . import nodes

    name = str(payload.get("name") or "Untitled graph").strip()[:80] or "Untitled graph"
    blocks = payload.get("blocks") or []
    if not isinstance(blocks, list) or len(blocks) > nodes.MAX_BLOCKS:
        raise HTTPException(422, f"blocks must be a list of at most {nodes.MAX_BLOCKS}")
    graph_id = payload.get("id") or None
    schedule_cron = payload.get("schedule_cron")
    if schedule_cron is not None:
        schedule_cron = str(schedule_cron).strip()
        if schedule_cron and nodes.parse_cron(schedule_cron) is None:
            raise HTTPException(
                422,
                f"invalid cron expression {schedule_cron!r} "
                "(5 fields: minute hour day-of-month month day-of-week)",
            )
    schedule_enabled = payload.get("schedule_enabled")
    saved = db.save_graph(
        _instance_scope(x_instance_id),
        name,
        blocks,
        graph_id=graph_id,
        schedule_cron=schedule_cron,
        schedule_enabled=None if schedule_enabled is None else bool(schedule_enabled),
    )
    if saved is None:
        raise HTTPException(404, "graph not found")
    return {"graph": _public_graph(saved), "check": nodes.check(blocks)}


@app.get("/api/nodes/graphs/{graph_id}")
def nodes_get(
    graph_id: str,
    x_instance_id: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
):
    graph = db.get_graph(graph_id, _instance_scope(x_instance_id))
    if not graph:
        raise HTTPException(404, "graph not found")
    return _public_graph(graph)


@app.delete("/api/nodes/graphs/{graph_id}", status_code=204)
def nodes_delete(
    graph_id: str,
    x_instance_id: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
):
    if not db.delete_graph(graph_id, _instance_scope(x_instance_id)):
        raise HTTPException(404, "graph not found")
    return None


@app.post("/api/nodes/graphs/{graph_id}/run", status_code=202)
def nodes_run(
    graph_id: str,
    x_instance_id: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
):
    from . import nodes

    scope = _instance_scope(x_instance_id)
    graph = db.get_graph(graph_id, scope)
    if not graph:
        raise HTTPException(404, "graph not found")
    verdict = nodes.check(graph["blocks"])
    if not verdict["ok"]:
        raise HTTPException(422, verdict["errors"])
    return nodes.start_run(scope, graph_id, verdict["blocks"])


@app.get("/api/nodes/runs/{run_id}/output")
def nodes_run_output(run_id: str):
    """Stream a finished run's still or video. Media elements cannot send the
    studio headers, so this is keyed by the run id (a random 128-bit hex); the
    file must sit inside the outputs or uploads folder, like the job media route."""
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise HTTPException(404, "output not found")
    run_row = db.get_run(run_id)
    raw = ((run_row or {}).get("output") or {}).get("path")
    if not raw:
        raise HTTPException(404, "output not found")
    candidate = Path(raw).resolve()
    roots = (config.OUTPUT_DIR.resolve(), config.UPLOAD_DIR.resolve())
    if not candidate.is_file() or not any(
        candidate.is_relative_to(root) for root in roots
    ):
        raise HTTPException(404, "output not found")
    media = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
    return FileResponse(candidate, media_type=media, filename=candidate.name)


@app.get("/api/nodes/runs/{run_id}")
def nodes_run_status(
    run_id: str,
    x_instance_id: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
):
    run_row = db.get_run(run_id, _instance_scope(x_instance_id))
    if not run_row:
        raise HTTPException(404, "run not found")
    return run_row


@app.post("/api/oris/script/check")
def oris_script_check(
    payload: dict = Body(...), x_api_key: str | None = Header(default=None)
):
    """Parse + type-check an Oris Script without running it (for editors/linters)."""
    from . import oscript

    profile = payload.get("profile") or "general"
    try:
        program = oscript.check(
            oscript.parse(str(payload.get("source") or "")),
            set(
                oris.AGENT_PROFILES.get(profile, oris.AGENT_PROFILES["general"])[
                    "tools"
                ]
            ),
        )
    except oscript.ScriptError as exc:
        return {"ok": False, "error": exc.to_dict()}
    return {"ok": True, "statements": len(program.body), "tools": program.tools}


@app.post("/api/oris/sessions/{session_id}/script")
def oris_script_run(
    session_id: str,
    payload: dict = Body(...),
    x_api_key: str | None = Header(default=None),
):
    """Run an Oris Script in a chat session. Syntax/scope errors return 422 before anything is queued."""
    if not agent.get_session(session_id):
        raise HTTPException(404, "session not found")
    context = payload.get("context") or {}
    if not isinstance(context, dict):
        raise HTTPException(422, "context must be a JSON object")
    result = oris.run_script(
        session_id,
        str(payload.get("source") or ""),
        str(payload.get("profile") or "general"),
        context,
    )
    if not result["ok"] and result.get("stage") == "check":
        raise HTTPException(422, result["error"])
    return result


@app.post("/api/antwan/sessions/{session_id}/series", status_code=201)
@app.post("/api/oris/sessions/{session_id}/series", status_code=201)
@app.post("/api/agent/sessions/{session_id}/series", status_code=201)
async def agent_generate_series(
    session_id: str,
    topic: str = Form(""),
    shot_count: int = Form(3),
    mode: str = Form("text_to_video"),
    model_type: str = Form(""),
    style_prompt: str = Form(""),
    template: str = Form(""),
    resolution: str = Form("832x480"),
    video_length: int = Form(81),
    num_inference_steps: int = Form(30),
    seed: int = Form(-1),
    shot_prompts: str = Form(""),
    files: list[UploadFile] = File(default=[]),
    x_api_key: str | None = Header(default=None),
):
    """Simple Series UI backend: plan N shots, queue one job per shot in order.

    shot_prompts (optional): a JSON list of 1-12 shot descriptions written by the
    user; when given, they replace the generic beats and shot_count is ignored.
    """
    if not agent.get_session(session_id):
        raise HTTPException(404, "session not found")
    if not topic.strip():
        raise HTTPException(422, "topic is required")
    explicit_shots: list[str] = []
    if shot_prompts.strip():
        try:
            parsed = json.loads(shot_prompts)
        except ValueError:
            raise HTTPException(422, "shot_prompts must be a JSON list of strings")
        if not isinstance(parsed, list) or not (1 <= len(parsed) <= 12):
            raise HTTPException(422, "shot_prompts needs 1 to 12 shots")
        for item in parsed:
            if not isinstance(item, str) or not item.strip() or len(item) > 500:
                raise HTTPException(422, "each shot needs text of 1 to 500 characters")
            explicit_shots.append(item.strip())
        shot_count = len(explicit_shots)
    if mode not in oris.MODES:
        raise HTTPException(422, f"Unknown mode {mode!r}")
    attachments = await _stream_save_uploads(
        files,
        oris.oris_upload_dir(session_id),
        max_files=None,
        total_cap_bytes=config.MAX_UPLOAD_MB * 1024 * 1024,
        dedupe=True,
    )
    # Planning + job creation can block (LLM planning): keep it off the loop.
    result = await asyncio.to_thread(
        oris.generate_series_jobs,
        session_id,
        {
            "topic": topic.strip(),
            "shot_count": shot_count,
            "mode": mode,
            "model_type": model_type
            or oris.TEMPLATES.get(mode, {}).get("model_type", ""),
            "template": template,
            "style_prompt": style_prompt,
            "resolution": resolution,
            "video_length": video_length,
            "num_inference_steps": num_inference_steps,
            "seed": seed,
            **({"shot_prompts": explicit_shots} if explicit_shots else {}),
        },
        attachments,
    )
    if result["status"] == "needs_input":
        raise HTTPException(422, result["summary"])
    oris.record_series_message(
        session_id, topic.strip(), result, attachments=attachments
    )
    return result


# Serve the static frontend at / (mounted last so /api/* wins)
from starlette.exceptions import HTTPException as _StarletteHTTPException  # noqa: E402


class _SPAFiles(StaticFiles):
    """Serve the built React app. Client routes (/jobs, /flow, ...) fall back to
    index.html; unknown /api paths and asset-looking paths stay real 404s."""

    async def get_response(self, path: str, scope):  # type: ignore[override]
        try:
            return await super().get_response(path, scope)
        except _StarletteHTTPException as exc:
            if exc.status_code != 404 or path.startswith("api") or Path(path).suffix:
                raise
            return await super().get_response("index.html", scope)


if FRONTEND_DIR.is_dir():
    app.mount("/", _SPAFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
