"""WanGP Studio backend: upload -> queue -> WanGP pipeline -> result.

Run:  uvicorn app.main:app --host 0.0.0.0 --port 8000   (from backend/)
"""
from __future__ import annotations

import json
import mimetypes
import re
import shutil
import uuid
from pathlib import Path

from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config, db, deepy
from .queue_worker import request_cancel, start_worker, stop_worker

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DIST_DIR = _REPO_ROOT / "frontend" / "dist"
# Production: serve the built Ant Design (Vite) bundle if present;
# otherwise fall back to the frontend/ source dir (dev via `npm run dev`).
FRONTEND_DIR = _DIST_DIR if (_DIST_DIR / "index.html").exists() else (_REPO_ROOT / "frontend")

# Model ids verified against WanGP's official docs/MODELS.md (modeltype: links,
# checked 2026-12-28 against wangp.ai / deepbeepmeep/WanGP). The UI also allows
# free text, and WANGP_MODE=api merges get_default_settings() for the chosen model.
DEFAULT_MODELS = [
    # --- Video recreate / edit (official "Video editing and outpainting" row) ---
    {"model_type": "bernini", "name": "Bernini-R — video-to-video + reference images", "mode": "video_recreate"},
    {"model_type": "vace_14B", "name": "Wan VACE 14B — masked edits, outpainting, pose/depth/motion control", "mode": "video_recreate"},
    {"model_type": "minimax_h3_control_pruned", "name": "MiniMax H3 ControlNet-Union Pruned — explicit controls, audio+video", "mode": "video_recreate"},
    {"model_type": "minimax_h3_ref2va_pruned", "name": "MiniMax H3 Ref2VA Pruned — reference images/videos/audio", "mode": "video_recreate"},
    {"model_type": "viggle_remake_edit", "name": "Viggle Remake Pruned 20B Edit — remake/edit a video", "mode": "video_recreate"},
    {"model_type": "scail2_14B", "name": "SCAIL-2 — character replacement in an existing video", "mode": "video_recreate"},
    {"model_type": "vace_lynx_14B", "name": "VACE Lynx 14B — identity-guided face replacement", "mode": "video_recreate"},
    {"model_type": "animate2", "name": "Wan 2.2 Animate 2 — motion/expression/camera transfer", "mode": "video_recreate"},
    # --- General text/image-to-video (official recommended starting points) ---
    {"model_type": "t2v_2_2", "name": "Wan 2.2 T2V — general text-to-video", "mode": "text_to_video"},
    {"model_type": "i2v_2_2", "name": "Wan 2.2 I2V — general image-to-video", "mode": "image_to_video"},
    {"model_type": "ti2v_2_2", "name": "Wan 2.2 TI2V 5B — smaller unified text/image-to-video", "mode": "image_to_video"},
    {"model_type": "ltx2_25_22B_distilled", "name": "LTX 2.5 Distilled 22B — fast 8-step, video+sound", "mode": "text_to_video"},
    {"model_type": "minimax_h3_fl2va_pruned", "name": "MiniMax H3 FL2VA Pruned — text/start/end frame, native stereo audio", "mode": "text_to_video"},
    {"model_type": "k6_lite_distill", "name": "Kandinsky 6 Lite Distilled 3B — small, text or start image, 5s/832x480 start", "mode": "text_to_video"},
]

@asynccontextmanager
async def lifespan(_app: FastAPI):
    config.ensure_dirs()
    start_worker()
    try:
        yield
    finally:
        stop_worker()


app = FastAPI(title="WanGP Studio", version="1.0.0", lifespan=lifespan)


def _check_key(x_api_key: str | None) -> None:
    if config.API_KEY and x_api_key != config.API_KEY:
        raise HTTPException(status_code=401, detail="Missing/invalid X-API-Key")


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "mode": config.WANGP_MODE,
        "wangp_root": str(config.WANGP_ROOT),
        "wangp_found": (config.WANGP_ROOT / "wgp.py").exists(),
        "auth_required": bool(config.API_KEY),
        "deepy": {**deepy.llm_configured(),
                  "planner": f"llm:{config.DEEPY_LLM_MODEL}" if config.DEEPY_LLM_MODEL else "local",
                  "tools": [t["name"] for t in deepy.TOOL_DEFS]},
    }


@app.get("/api/models")
def models():
    return {"models": DEFAULT_MODELS, "note": "model_type is free text — copy it from WanGP Export Settings"}


def _public_job(job: dict) -> dict:
    """Strip absolute server paths; expose basenames only."""
    out = {k: v for k, v in job.items() if k not in {"inputs", "outputs"}}
    out["input_names"] = [Path(p).name for p in job.get("inputs", [])]
    out["output_names"] = [Path(p).name for p in job.get("outputs", [])]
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
    x_api_key: str | None = Header(default=None),
):
    _check_key(x_api_key)
    if mode not in {"text_to_video", "image_to_video", "video_recreate", "text_to_image"}:
        raise HTTPException(422, f"Unknown mode {mode!r}")
    if mode != "text_to_video" and not prompt.strip() and not files:
        raise HTTPException(422, "Provide a prompt and/or a reference file")
    try:
        extra = json.loads(settings or "{}")
        if not isinstance(extra, dict):
            raise ValueError()
    except Exception:
        raise HTTPException(422, "settings must be a JSON object")

    job = db.create_job(
        mode=mode, prompt=prompt, negative_prompt=negative_prompt, model_type=model_type,
        resolution=resolution, video_length=video_length,
        num_inference_steps=num_inference_steps, seed=seed, settings=extra,
    )
    upload_dir = db.job_dir(job["id"])
    upload_dir.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    max_bytes = config.MAX_UPLOAD_MB * 1024 * 1024
    for f in files or []:
        if not f.filename:
            continue
        ext = Path(f.filename).suffix.lower()
        if ext not in config.ALLOWED_EXTENSIONS:
            raise HTTPException(422, f"File type {ext!r} not allowed: {f.filename}")
        dest = upload_dir / _safe_name(f.filename)
        size = 0
        with dest.open("wb") as out:
            while chunk := await f.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    dest.unlink(missing_ok=True)
                    raise HTTPException(413, f"{f.filename} exceeds {config.MAX_UPLOAD_MB} MB")
                out.write(chunk)
        saved.append(str(dest))

    if mode == "image_to_video" and not any(p.lower().endswith((".png", ".jpg", ".jpeg", ".webp")) for p in saved):
        raise HTTPException(422, "image_to_video needs an image upload (start frame)")
    if mode == "video_recreate" and not any(p.lower().endswith((".mp4", ".mov", ".webm", ".mkv", ".avi")) for p in saved):
        raise HTTPException(422, "video_recreate needs a reference video upload")

    db.update_job(job["id"], inputs=saved)
    return _public_job(db.get_job(job["id"]))


@app.get("/api/jobs")
def list_jobs(limit: int = 100):
    # Only expose basenames for outputs/inputs in list view + a playable URL.
    return {"jobs": [_public_job(j) for j in db.list_jobs(limit=min(limit, 500))]}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return _public_job(job)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str, x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    if job["status"] == "queued":
        db.update_job(job_id, status="cancelled", stage="Cancelled", progress=0)
    elif job["status"] == "running":
        request_cancel(job_id)
        db.update_job(job_id, stage="Cancelling...")
    return _public_job(db.get_job(job_id))


@app.post("/api/jobs/{job_id}/retry", status_code=201)
def retry_job(job_id: str, x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    old = db.get_job(job_id)
    if not old:
        raise HTTPException(404, "job not found")
    # Copy uploads into the new job dir so the retry is self-contained.
    new = db.create_job(
        mode=old["mode"], prompt=old["prompt"], negative_prompt=old["negative_prompt"],
        model_type=old["model_type"], resolution=old["resolution"],
        video_length=old["video_length"], num_inference_steps=old["num_inference_steps"],
        seed=old["seed"], settings=old.get("settings") or {},
    )
    dest_dir = db.job_dir(new["id"])
    dest_dir.mkdir(parents=True, exist_ok=True)
    copied = []
    for p in old.get("inputs", []):
        src = Path(p)
        if src.exists():
            dst = dest_dir / src.name
            shutil.copyfile(src, dst)
            copied.append(str(dst))
    db.update_job(new["id"], inputs=copied)
    return _public_job(db.get_job(new["id"]))


@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: str, x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    if not db.get_job(job_id):
        raise HTTPException(404, "job not found")
    if db.get_job(job_id)["status"] == "running":
        raise HTTPException(409, "cancel the job first")
    shutil.rmtree(db.job_dir(job_id), ignore_errors=True)
    shutil.rmtree(db.job_output_dir(job_id), ignore_errors=True)
    db.delete_job(job_id)
    return JSONResponse(status_code=204, content=None)


@app.get("/api/jobs/{job_id}/files/{filename}")
def serve_file(job_id: str, filename: str):
    """Serve an input/output file (range requests handled by FileResponse)."""
    name = Path(filename).name  # strips any ../ traversal
    for base in (db.job_output_dir(job_id), db.job_dir(job_id)):
        candidate = base / name
        if candidate.is_file():
            media = mimetypes.guess_type(name)[0] or "application/octet-stream"
            return FileResponse(candidate, media_type=media, filename=name)
    raise HTTPException(404, "file not found")


# --------------------------------------------------------------------------
# Our own Deepy agent (backend/app/deepy.py)
# --------------------------------------------------------------------------
@app.get("/api/deepy/tools")
def deepy_tools():
    return {"tools": deepy.TOOL_DEFS, "templates": deepy.TEMPLATES,
            "planner": "llm" if config.DEEPY_LLM_MODEL else "local"}


@app.get("/api/deepy/sessions")
def deepy_list_sessions():
    return {"sessions": deepy.list_sessions()}


@app.post("/api/deepy/sessions", status_code=201)
def deepy_create_session(payload: dict | None = None, x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    return deepy.create_session(title=(payload or {}).get("title", ""))


@app.get("/api/deepy/sessions/{session_id}")
def deepy_get_session(session_id: str):
    session = deepy.get_session(session_id)
    if not session:
        raise HTTPException(404, "session not found")
    return session


@app.delete("/api/deepy/sessions/{session_id}", status_code=204)
def deepy_delete_session(session_id: str, x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    if not deepy.get_session(session_id):
        raise HTTPException(404, "session not found")
    deepy.delete_session(session_id)
    return JSONResponse(status_code=204, content=None)


@app.post("/api/deepy/sessions/{session_id}/messages")
async def deepy_send_message(
    session_id: str,
    message: str = Form(""),
    context: str = Form("{}"),
    files: list[UploadFile] = File(default=[]),
    x_api_key: str | None = Header(default=None),
):
    _check_key(x_api_key)
    if not deepy.get_session(session_id):
        raise HTTPException(404, "session not found")
    if not message.strip() and not files:
        raise HTTPException(422, "message is empty")
    try:
        ctx = json.loads(context or "{}")
        if not isinstance(ctx, dict):
            raise ValueError()
    except Exception:
        raise HTTPException(422, "context must be a JSON object")
    upload_dir = deepy.deepy_upload_dir(session_id)
    attachments: list[Path] = []
    max_bytes = config.MAX_UPLOAD_MB * 1024 * 1024
    for f in files or []:
        if not f.filename:
            continue
        ext = Path(f.filename).suffix.lower()
        if ext not in config.ALLOWED_EXTENSIONS:
            raise HTTPException(422, f"File type {ext!r} not allowed: {f.filename}")
        dest = upload_dir / _safe_name(f.filename)
        if dest.exists():  # keep both versions
            dest = upload_dir / f"{uuid.uuid4().hex[:6]}_{_safe_name(f.filename)}"
        size = 0
        with dest.open("wb") as out:
            while chunk := await f.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    dest.unlink(missing_ok=True)
                    raise HTTPException(413, f"{f.filename} exceeds {config.MAX_UPLOAD_MB} MB")
                out.write(chunk)
        attachments.append(dest)
    try:
        return deepy.handle_message(session_id, message, attachments, ctx)
    except KeyError:
        raise HTTPException(404, "session not found")


@app.post("/api/deepy/sessions/{session_id}/series", status_code=201)
async def deepy_generate_series(
    session_id: str,
    topic: str = Form(""),
    shot_count: int = Form(3),
    mode: str = Form("text_to_video"),
    model_type: str = Form(""),
    style_prompt: str = Form(""),
    resolution: str = Form("832x480"),
    video_length: int = Form(81),
    num_inference_steps: int = Form(30),
    seed: int = Form(-1),
    files: list[UploadFile] = File(default=[]),
    x_api_key: str | None = Header(default=None),
):
    """Simple Series UI backend: plan N shots, queue one job per shot in order."""
    _check_key(x_api_key)
    if not deepy.get_session(session_id):
        raise HTTPException(404, "session not found")
    if not topic.strip():
        raise HTTPException(422, "topic is required")
    if mode not in deepy.MODES:
        raise HTTPException(422, f"Unknown mode {mode!r}")
    upload_dir = deepy.deepy_upload_dir(session_id)
    attachments: list[Path] = []
    max_bytes = config.MAX_UPLOAD_MB * 1024 * 1024
    for f in files or []:
        if not f.filename:
            continue
        ext = Path(f.filename).suffix.lower()
        if ext not in config.ALLOWED_EXTENSIONS:
            raise HTTPException(422, f"File type {ext!r} not allowed: {f.filename}")
        dest = upload_dir / _safe_name(f.filename)
        if dest.exists():
            dest = upload_dir / f"{uuid.uuid4().hex[:6]}_{_safe_name(f.filename)}"
        size = 0
        with dest.open("wb") as out:
            while chunk := await f.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    dest.unlink(missing_ok=True)
                    raise HTTPException(413, f"{f.filename} exceeds {config.MAX_UPLOAD_MB} MB")
                out.write(chunk)
        attachments.append(dest)
    result = deepy.generate_series_jobs(session_id, {
        "topic": topic.strip(), "shot_count": shot_count, "mode": mode,
        "model_type": model_type or deepy.TEMPLATES.get(mode, {}).get("model_type", ""),
        "style_prompt": style_prompt, "resolution": resolution,
        "video_length": video_length, "num_inference_steps": num_inference_steps, "seed": seed,
    }, attachments)
    if result["status"] == "needs_input":
        raise HTTPException(422, result["summary"])
    deepy.record_series_message(session_id, topic.strip(), result, attachments=attachments)
    return result


# Serve the static frontend at / (mounted last so /api/* wins)
if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
