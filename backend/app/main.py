"""Antwan backend (WanGP Studio): upload -> queue -> WanGP pipeline -> result.

Run:  uvicorn app.main:app --host 0.0.0.0 --port 8000   (from backend/)
"""

from __future__ import annotations

import asyncio
import threading
import hashlib
import json
import mimetypes
import re
import shutil
import traceback
import uuid
import zipfile
from pathlib import Path

from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import (
    Body,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from . import (
    auth,
    billing,
    config,
    credentials,
    db,
    llm,
    mailer,
    oris,
    pipeline_bundle,
    presets,
)

# Website-entered credentials (data/credentials.json) override env defaults.
credentials.apply_saved_credentials()

antwan = oris  # compat alias (app name; app.antwan/app.agent shims too)
agent = oris  # compat alias
from .models_catalog import DEFAULT_MODELS, find_model  # noqa: E402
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
        yield
    finally:
        stop_scheduler()
        stop_worker()


app = FastAPI(title="Antwan", version="1.0.0", lifespan=lifespan)

from . import errors as _errors  # noqa: E402

_errors.install(app)
app.add_middleware(auth.SaaSAuthMiddleware)


def _check_key(x_api_key: str | None) -> None:
    # SaaS: an authenticated user (or the service key, via middleware) passes.
    if auth.current_user_id.get() is not None or auth.current_is_service.get():
        return
    if config.API_KEY and x_api_key != config.API_KEY:
        raise HTTPException(status_code=401, detail="Missing/invalid X-API-Key")


def _check_service_key(x_api_key: str | None) -> None:
    """Platform-level endpoints (credentials, pipeline bundle): the shared
    service key only — per-user tokens intentionally do not pass."""
    if config.API_KEY and x_api_key != config.API_KEY:
        raise HTTPException(status_code=401, detail="Missing/invalid X-API-Key")


def _check_quota(kind: str, user_id: int) -> None:
    """Plan limits for signed-in users (anonymous/service are unlimited)."""
    try:
        if kind == "job":
            billing.check_job_quota(user_id)
        else:
            billing.check_oris_quota(user_id)
    except billing.QuotaExceeded as exc:
        raise HTTPException(429, str(exc))


def _check_admin(x_api_key: str | None) -> None:
    """Admin surface: instance admins (by token) or the service key."""
    if auth.current_is_service.get():
        return
    uid = auth.current_user_id.get()
    if uid is not None:
        user = db.user_by_id(uid)
        if user and user.get("is_admin") and not user.get("is_disabled"):
            return
    if config.API_KEY and x_api_key == config.API_KEY:
        return
    raise HTTPException(403, "admin access required")


def _check_rate(route: str, email: str) -> None:
    if auth.rate_limited(route, email):
        raise HTTPException(429, "too many attempts — try again in a minute")


def _audit(
    user: dict | None,
    action: str,
    target: str = "",
    detail: str = "",
    actor_email: str = "",
) -> None:
    """Append a security/account event (admin-visible via /api/admin/audit)."""
    db.record_audit(
        user["id"] if user else None,
        actor_email or (user or {}).get("email", ""),
        action,
        target,
        detail,
    )


def _admin_actor() -> dict | None:
    uid = auth.current_user_id.get()
    return db.user_by_id(uid) if uid is not None else None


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


async def _stream_save_uploads(
    files, dest_dir: Path, *, max_files: int | None, total_cap_bytes: int, dedupe: bool
) -> list[Path]:
    """Stream uploads into dest_dir with extension allowlist + per-file and
    total size caps (+ optional file-count cap). Names are sanitized and
    optionally deduped. On ANY failure, everything this call already saved
    is removed — rejected uploads never leave partial files behind."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    named = [f for f in (files or []) if f.filename]
    if max_files is not None and len(named) > max_files:
        raise HTTPException(422, f"too many files: {len(named)} (max {max_files})")
    mb = total_cap_bytes // (1024 * 1024)
    saved: list[Path] = []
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
            with dest.open("wb") as out:
                while chunk := await f.read(1024 * 1024):
                    size += len(chunk)
                    total += len(chunk)
                    if size > total_cap_bytes or total > total_cap_bytes:
                        dest.unlink(missing_ok=True)
                        raise HTTPException(413, f"{f.filename} exceeds {mb} MB")
                    out.write(chunk)
            saved.append(dest)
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
def health(x_instance_id: str | None = Header(default="default")):
    clean_instance = (
        "".join(ch for ch in (x_instance_id or "default") if ch.isalnum() or ch in "_-")
        or "default"
    )
    oris_info = {
        "name": oris.AGENT_NAME,
        "reference": "Antwan's own model — native implementation (backend/app/oris.py)",
        "workflow": oris.WORKFLOW,
        **oris.llm_configured(),
        "planner": oris.MODEL.planner_label(),
        "tools": [t["name"] for t in oris.TOOL_DEFS],
    }
    return {
        "ok": True,
        "instance_id": clean_instance,
        "mode": config.WANGP_MODE,
        "wangp_root": str(config.WANGP_ROOT),
        "wangp_found": (config.WANGP_ROOT / "wgp.py").exists(),
        "tela": tela_info(),
        "auth_required": bool(config.API_KEY),
        "user_auth_required": bool(config.REQUIRE_AUTH),
        "registration_open": auth.registration_open(),
        "queue": {
            "worker_alive": worker_alive(),
            "workers": config.WORKERS,
            "workers_alive": workers_alive(),
            "counts": db.status_counts(),
        },
        "scheduler_alive": scheduler_alive(),
        "app": {"name": "Antwan", "model": "Oris"},
        "model": oris_info,
        "oris": oris_info,
        "antwan": oris_info,  # alias (app name; the agent was briefly called Antwan)
        "agent": oris_info,  # backward-compat alias (pre-Oris clients)
    }


@app.post("/api/auth/register", status_code=201)
def auth_register(payload: dict = Body(default={})):
    email = str((payload or {}).get("email") or "").strip()
    password = str((payload or {}).get("password") or "")
    _check_rate("register", email)
    if not auth.registration_open():
        raise HTTPException(403, "registration is closed")
    if email.count("@") != 1 or len(email) < 3 or " " in email:
        raise HTTPException(422, "invalid email")
    if len(password) < 8:
        raise HTTPException(422, "password must be at least 8 characters")
    if db.user_by_email(email):
        raise HTTPException(409, "email already registered")
    # Bootstrap: the first account is the instance admin.
    user = db.create_user(
        email, auth.hash_password(password), is_admin=db.count_users() == 0
    )
    token = auth.create_verification_token(user["id"])
    if token:
        mailer.send_verification_email(email, token)
    _audit(user, "auth.register")
    return {"token": auth.issue_token(user["id"]), "user": auth.public_user(user)}


@app.post("/api/auth/login")
def auth_login(payload: dict = Body(default={})):
    payload = payload or {}
    email = str(payload.get("email") or "")
    _check_rate("login", email)
    user = auth.authenticate(email, str(payload.get("password") or ""))
    if not user:
        _audit(None, "auth.login_failed", actor_email=email)
        raise HTTPException(401, "invalid email or password")
    _audit(user, "auth.login")
    return {"token": auth.issue_token(user["id"]), "user": auth.public_user(user)}


@app.get("/api/auth/me")
def auth_me():
    uid = auth.current_user_id.get()
    user = db.user_by_id(uid) if uid is not None else None
    if not user:
        raise HTTPException(401, "not authenticated")
    return {"user": auth.public_user(user)}


@app.post("/api/auth/forgot-password")
def auth_forgot_password(payload: dict = Body(default={})):
    # Always 200: the response must not reveal whether the email exists.
    # The token is minted + stored hashed; mailer sends it when SMTP is set.
    email = str((payload or {}).get("email") or "")
    _check_rate("forgot-password", email)
    token = auth.create_reset_token(email)
    if token:
        mailer.send_password_reset(email, token)
        _audit(db.user_by_email(email), "auth.password_reset_requested")
    return {"ok": True}


@app.post("/api/auth/reset-password")
def auth_reset_password(payload: dict = Body(default={})):
    payload = payload or {}
    password = str(payload.get("password") or "")
    if len(password) < 8:
        raise HTTPException(422, "password must be at least 8 characters")
    uid = auth.consume_reset_token(str(payload.get("token") or ""), password)
    if uid is None:
        raise HTTPException(400, "invalid or expired reset token")
    _audit(db.user_by_id(uid), "auth.password_reset")
    return {"ok": True}


@app.post("/api/auth/verify-email")
def auth_verify_email(payload: dict = Body(default={})):
    uid = auth.consume_verification_token(str((payload or {}).get("token") or ""))
    if uid is None:
        raise HTTPException(400, "invalid or expired verification token")
    _audit(db.user_by_id(uid), "auth.email_verified")
    return {"ok": True}


@app.post("/api/auth/resend-verification")
def auth_resend_verification(payload: dict = Body(default={})):
    # Always 200 (no enumeration); mail is sent only when the account
    # exists, is enabled, and is not yet verified.
    email = str((payload or {}).get("email") or "")
    _check_rate("resend-verification", email)
    token = auth.verification_token_for_email(email)
    if token:
        mailer.send_verification_email(email, token)
    return {"ok": True}


@app.post("/api/auth/change-password")
def auth_change_password(payload: dict = Body(default={})):
    user = _current_user()
    _check_rate("change-password", user["email"])
    payload = payload or {}
    if not auth.verify_password(
        str(payload.get("current_password") or ""), user["password_hash"]
    ):
        raise HTTPException(401, "current password is incorrect")
    new_password = str(payload.get("new_password") or "")
    if len(new_password) < 8:
        raise HTTPException(422, "password must be at least 8 characters")
    # Stamps password_changed_at (revoking older tokens), so the caller
    # gets a fresh token to stay signed in.
    db.set_password_hash(user["id"], auth.hash_password(new_password))
    _audit(user, "auth.password_changed")
    return {
        "token": auth.issue_token(user["id"]),
        "user": auth.public_user(db.user_by_id(user["id"])),
    }


@app.post("/api/auth/change-email")
def auth_change_email(payload: dict = Body(default={})):
    user = _current_user()
    _check_rate("change-email", user["email"])
    payload = payload or {}
    if not auth.verify_password(
        str(payload.get("current_password") or ""), user["password_hash"]
    ):
        raise HTTPException(401, "current password is incorrect")
    new_email = str(payload.get("new_email") or "").strip()
    if new_email.count("@") != 1 or len(new_email) < 3 or " " in new_email:
        raise HTTPException(422, "invalid email")
    existing = db.user_by_email(new_email)
    if existing and existing["id"] != user["id"]:
        raise HTTPException(409, "email already registered")
    db.set_user_email(user["id"], new_email)  # resets is_verified
    token = auth.create_verification_token(user["id"])
    if token:
        mailer.send_verification_email(new_email, token)
    _audit(user, "auth.email_changed", target=new_email, detail=f"from {user['email']}")
    return {"user": auth.public_user(db.user_by_id(user["id"]))}


@app.post("/api/auth/logout")
def auth_logout():
    # Stateless tokens: logout is client-side (discard the token).
    return {"ok": True}


def _current_user() -> dict:
    uid = auth.current_user_id.get()
    user = db.user_by_id(uid) if uid is not None else None
    if not user:
        raise HTTPException(401, "not authenticated")
    return user


def _require_billing_user() -> int:
    uid = auth.current_user_id.get()
    if uid is None:
        raise HTTPException(401, "not authenticated")
    return uid


@app.get("/api/billing/plans")
def billing_plans():
    return {"plans": [{"key": k, **v} for k, v in billing.PLANS.items()]}


@app.get("/api/billing/subscription")
def billing_get_subscription():
    return billing.snapshot(_require_billing_user())


@app.post("/api/billing/subscribe")
def billing_subscribe(payload: dict = Body(default={})):
    plan = str((payload or {}).get("plan") or "")
    if plan not in billing.PLANS:
        raise HTTPException(422, "unknown plan")
    uid = _require_billing_user()
    if billing.provider_configured():
        # Real provider: pending row + checkout hand-off; the signed
        # webhook activates the plan once payment clears.
        result = billing.start_checkout(uid, plan)
        _audit(db.user_by_id(uid), "billing.checkout_started", target=plan)
        return result
    # Stub checkout (no provider configured): activates immediately.
    snapshot = billing.subscribe(uid, plan)
    _audit(db.user_by_id(uid), "billing.subscribe", target=plan)
    return snapshot


@app.post("/api/billing/cancel")
def billing_cancel():
    uid = _require_billing_user()
    snapshot = billing.cancel(uid)
    _audit(db.user_by_id(uid), "billing.cancel", target=snapshot.get("plan", ""))
    return snapshot


@app.post("/api/billing/webhook")
async def billing_webhook(request: Request):
    """Provider events, HMAC-signed (X-Billing-Signature: sha256=<hex>).

    The signature is the auth — there is no user token on provider calls.
    404 while no provider is configured (secret unset), 401 on a bad
    signature, 400/422 on malformed events.
    """
    if not billing.provider_configured():
        raise HTTPException(404, "billing webhooks are not configured")
    body = await request.body()
    if not billing.verify_webhook_signature(
        body, request.headers.get("X-Billing-Signature", "")
    ):
        raise HTTPException(401, "invalid webhook signature")
    try:
        event = json.loads(body or b"{}")
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(422, "invalid JSON body") from None
    if not isinstance(event, dict):
        raise HTTPException(422, "webhook event must be a JSON object")
    try:
        result = billing.apply_webhook(event)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    action = {
        "payment.succeeded": "billing.payment_succeeded",
        "payment.failed": "billing.payment_failed",
        "subscription.canceled": "billing.subscription_canceled",
    }.get(result["type"])
    if action:
        _audit(
            db.user_by_id(result["user_id"]),
            action,
            target=result.get("plan") or "",
        )
    return {"ok": True, "event": result["type"], "ignored": bool(result.get("ignored"))}


@app.get("/api/billing/usage-history")
def billing_usage_history(days: int = 7):
    return {"days": billing.usage_history(_require_billing_user(), days)}


@app.get("/api/admin/users")
def admin_list_users(x_api_key: str | None = Header(default=None)):
    _check_admin(x_api_key)
    today = billing.day_start_iso()
    users = []
    for u in db.list_users():
        plan, _limits, sub = billing.effective(u["id"])
        users.append(
            {
                "id": u["id"],
                "email": u["email"],
                "is_admin": bool(u.get("is_admin")),
                "is_disabled": bool(u.get("is_disabled")),
                "created_at": u.get("created_at"),
                "plan": plan,
                "subscription_status": (sub or {}).get("status") or "free",
                "jobs_today": db.count_jobs_since(u["id"], today),
            }
        )
    return {"users": users}


@app.get("/api/admin/overview")
def admin_overview(x_api_key: str | None = Header(default=None)):
    _check_admin(x_api_key)
    today = billing.day_start_iso()
    users = db.list_users()
    return {
        "users": len(users),
        "admins": sum(1 for u in users if u.get("is_admin")),
        "disabled": sum(1 for u in users if u.get("is_disabled")),
        "pro_subscriptions": sum(
            1 for u in users if billing.effective(u["id"])[0] == "pro"
        ),
        "jobs_today": sum(db.count_jobs_since(u["id"], today) for u in users),
    }


@app.post("/api/admin/users/{user_id}/plan")
def admin_set_plan(
    user_id: int,
    payload: dict = Body(default={}),
    x_api_key: str | None = Header(default=None),
):
    _check_admin(x_api_key)
    plan = str((payload or {}).get("plan") or "")
    if plan not in billing.PLANS:
        raise HTTPException(422, "unknown plan")
    if not db.user_by_id(user_id):
        raise HTTPException(404, "user not found")
    _actor = _admin_actor()
    _audit(
        _actor,
        "admin.plan_grant",
        target=(db.user_by_id(user_id) or {}).get("email", ""),
        detail=plan,
        actor_email="service-key" if _actor is None else "",
    )
    return billing.subscribe(user_id, plan)  # admin grant: same activation


@app.post("/api/admin/users/{user_id}/disable")
def admin_disable_user(user_id: int, x_api_key: str | None = Header(default=None)):
    _check_admin(x_api_key)
    if not db.user_by_id(user_id):
        raise HTTPException(404, "user not found")
    db.set_user_disabled(user_id, True)
    _actor = _admin_actor()
    _audit(
        _actor,
        "admin.user_disabled",
        target=(db.user_by_id(user_id) or {}).get("email", ""),
        actor_email="service-key" if _actor is None else "",
    )
    return {"ok": True, "user_id": user_id, "is_disabled": True}


@app.post("/api/admin/users/{user_id}/enable")
def admin_enable_user(user_id: int, x_api_key: str | None = Header(default=None)):
    _check_admin(x_api_key)
    if not db.user_by_id(user_id):
        raise HTTPException(404, "user not found")
    db.set_user_disabled(user_id, False)
    _actor = _admin_actor()
    _audit(
        _actor,
        "admin.user_enabled",
        target=(db.user_by_id(user_id) or {}).get("email", ""),
        actor_email="service-key" if _actor is None else "",
    )
    return {"ok": True, "user_id": user_id, "is_disabled": False}


@app.get("/api/admin/audit")
def admin_get_audit(limit: int = 100, x_api_key: str | None = Header(default=None)):
    _check_admin(x_api_key)
    return {"events": db.list_audit(max(1, min(limit, 500)))}


@app.post("/api/jobs/{job_id}/share")
def share_job(
    job_id: str,
    payload: dict = Body(default={}),
    x_api_key: str | None = Header(default=None),
):
    """Owner toggle: make a finished job public for showcase links."""
    _check_key(x_api_key)
    _visible_job(job_id)
    public = bool((payload or {}).get("public"))
    db.set_job_public(job_id, public)
    uid = auth.current_user_id.get()
    _audit(
        db.user_by_id(uid) if uid is not None else None,
        "job.shared" if public else "job.unshared",
        target=job_id,
    )
    return {"id": job_id, "is_public": public}


@app.get("/api/public/jobs")
def list_public_showcase(limit: int = 24):
    """Showcase wall: recent shared, finished jobs (anonymous)."""
    jobs = db.get_public_jobs(max(1, min(limit, 48)))
    return {"jobs": [_showcase_job(j) for j in jobs]}


@app.get("/api/public/jobs/{job_id}")
def get_public_showcase_job(job_id: str):
    job = db.get_public_job(job_id)
    if not job:
        raise HTTPException(404, "not found")
    return _showcase_job(job)


@app.get("/api/public/jobs/{job_id}/files/{filename}")
def serve_public_file(job_id: str, filename: str):
    """Showcase twin of serve_file for shared jobs (anonymous)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        raise HTTPException(404, "file not found")
    if not db.get_public_job(job_id):
        raise HTTPException(404, "file not found")
    name = Path(filename).name  # strips any ../ traversal
    for base in (db.job_output_dir(job_id), db.job_dir(job_id)):
        candidate = (base / name).resolve()
        if candidate.is_file() and candidate.parent == base.resolve():
            media = mimetypes.guess_type(name)[0] or "application/octet-stream"
            return FileResponse(candidate, media_type=media, filename=name)
    raise HTTPException(404, "file not found")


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
    _check_key(x_api_key)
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
            "resolution": resolution,
            "video_length": video_length,
            "num_inference_steps": num_inference_steps,
            "seed": seed,
            "settings": extra,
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
    _check_service_key(x_api_key)
    return credentials.status()


@app.post("/api/credentials")
def credentials_save(
    payload: dict = Body(default={}), x_api_key: str | None = Header(default=None)
):
    """Save Colab/LLM credentials from the website panel; applied immediately.

    Password fields left empty keep the saved secret; set a clear_* flag to
    remove one. Secrets are stored server-side only and never returned.
    """
    _check_service_key(x_api_key)
    try:
        return credentials.save_credentials(payload or {})
    except ValueError as e:
        raise HTTPException(422, detail=str(e))


@app.post("/api/credentials/test-colab")
def credentials_test_colab(x_api_key: str | None = Header(default=None)):
    """Probe the saved Colab bridge health endpoint (no secrets returned)."""
    _check_service_key(x_api_key)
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
    _check_service_key(x_api_key)
    return pipeline_bundle.start_install((payload or {}).get("url") or None)


@app.get("/api/pipeline-bundle/status")
def pipeline_bundle_status(x_api_key: str | None = Header(default=None)):
    """Current pipeline-bundle install state (idle/running/succeeded/failed)."""
    _check_service_key(x_api_key)
    return pipeline_bundle.get_status()


@app.post("/api/credentials/test-llm")
def credentials_test_llm(x_api_key: str | None = Header(default=None)):
    """Send one tiny request to the configured LLM (OpenAI or Ollama) and report
    whether it answered. Never returns the API key."""
    _check_service_key(x_api_key)
    return llm.ping()


def _public_job(job: dict) -> dict:
    """Strip absolute server paths; expose basenames only."""
    out = {k: v for k, v in job.items() if k not in {"inputs", "outputs", "user_id"}}
    out["input_names"] = [Path(p).name for p in job.get("inputs", [])]
    # Only files that still exist: a deleted output must not show as a broken card.
    out["output_names"] = [
        Path(p).name for p in job.get("outputs", []) if Path(p).is_file()
    ]
    # Poster thumbnails (<video-stem>.jpg/.png/.webp beside the video),
    # keyed by video basename so the UI pairs them without guessing.
    posters: dict[str, str] = {}
    for p in job.get("outputs", []):
        path = Path(p)
        if path.suffix.lower() not in {".mp4", ".webm", ".mov", ".mkv"}:
            continue
        if not path.is_file():
            continue
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            candidate = path.with_suffix(ext)
            if candidate.is_file():
                posters[path.name] = candidate.name
                break
    out["posters"] = posters
    return out


def _showcase_job(job: dict) -> dict:
    """Public-safe showcase view: no paths, owner, or settings."""
    pub = _public_job(job)
    model_type = pub.get("model_type") or ""
    entry = find_model(model_type) if model_type else None
    # Catalog names read "Friendly title — what it does"; the showcase
    # shows the title, never the raw id (unknown ids pass through).
    model_name = (entry["name"].split(" — ")[0] if entry else model_type) or ""
    outputs = pub.get("output_names") or []
    posters = pub.get("posters") or {}
    first_video = next(
        (n for n in outputs if n.lower().endswith((".mp4", ".webm", ".mov"))),
        None,
    )
    return {
        "id": pub["id"],
        "prompt": pub.get("prompt") or "",
        "mode": pub.get("mode") or "",
        "model_type": model_type,
        "model_name": model_name,
        "resolution": pub.get("resolution") or "",
        "created_at": pub.get("created_at") or "",
        "outputs": outputs,
        "poster": posters.get(first_video) if first_video else None,
    }


def _visible_job(job_id: str) -> dict:
    """Fetch a job enforcing SaaS ownership: a signed-in user sees only
    their own jobs (404, not 403, so existence doesn't leak). Anonymous /
    service-key / auth-off callers keep the legacy unscoped behavior."""
    job = db.get_job(job_id)
    uid = auth.current_user_id.get()
    if not job or (uid is not None and job.get("user_id") != uid):
        raise HTTPException(404, "job not found")
    return job


def _visible_session(session_id: str) -> dict:
    session = agent.get_session(session_id)
    uid = auth.current_user_id.get()
    if not session or (uid is not None and session.get("user_id") != uid):
        raise HTTPException(404, "session not found")
    return session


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
):
    _check_key(x_api_key)
    _uid = auth.current_user_id.get()
    if _uid is not None:
        _check_quota("job", _uid)
    files = _form_files(files, start_image, end_image, ref_video)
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
            mode=mode,
            prompt=prompt,
            negative_prompt=negative_prompt,
            model_type=model_type,
            resolution=resolution,
            video_length=video_length,
            num_inference_steps=num_inference_steps,
            seed=seed,
            settings=extra,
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
    inst = (
        "".join(ch for ch in (x_instance_id or "") if ch.isalnum() or ch in "_-")
        or None
    )
    # Only expose basenames for outputs/inputs in list view + a playable URL.
    return {
        "jobs": [
            _public_job(j)
            for j in db.list_jobs(
                limit=max(1, min(limit, 500)),
                instance_id=inst,
                user_id=auth.current_user_id.get(),
            )
        ]
    }


@app.get("/api/jobs/stream")
async def stream_jobs(x_instance_id: str | None = Header(default=None)):
    """Live job feed (Server-Sent Events): the same public rows as
    GET /api/jobs, pushed whenever anything changes (1 Hz DB poll).

    The studio uses this for live progress/stage and completion alerts;
    the regular poller stays as the fallback when a proxy blocks SSE.
    """
    inst = (
        "".join(ch for ch in (x_instance_id or "") if ch.isalnum() or ch in "_-")
        or None
    )
    uid = auth.current_user_id.get()

    async def events():
        last_sig = None
        while True:
            try:
                rows = [
                    _public_job(j)
                    for j in db.list_jobs(200, instance_id=inst, user_id=uid)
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
    return _public_job(_visible_job(job_id))


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str, x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    job = _visible_job(job_id)
    if job["status"] == "queued":
        db.update_job(job_id, status="cancelled", stage="Cancelled", progress=0)
    elif job["status"] == "running":
        request_cancel(job_id)
        db.update_job(job_id, stage="Cancelling...")
    return _public_job(db.get_job(job_id))


@app.post("/api/jobs/{job_id}/retry", status_code=201)
def retry_job(job_id: str, x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    old = _visible_job(job_id)
    # Copy uploads into the new job dir so the retry is self-contained.
    new = db.create_job(
        mode=old["mode"],
        prompt=old["prompt"],
        negative_prompt=old["negative_prompt"],
        model_type=old["model_type"],
        resolution=old["resolution"],
        video_length=old["video_length"],
        num_inference_steps=old["num_inference_steps"],
        seed=old["seed"],
        settings=old.get("settings") or {},
        user_id=old.get("user_id"),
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
    _check_key(x_api_key)
    if _visible_job(job_id)["status"] == "running":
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
    _visible_job(job_id)
    name = Path(filename).name  # strips any ../ traversal
    for base in (db.job_output_dir(job_id), db.job_dir(job_id)):
        candidate = (base / name).resolve()
        if candidate.is_file() and candidate.parent == base.resolve():
            media = mimetypes.guess_type(name)[0] or "application/octet-stream"
            return FileResponse(candidate, media_type=media, filename=name)
    raise HTTPException(404, "file not found")


def _zip_response(
    entries, filename: str, extra_headers: dict | None = None
) -> FileResponse:
    """Zip (path, arcname) entries into a temp file and stream it back.
    The previous BytesIO approach buffered the entire archive in RAM —
    with big outputs that could be gigabytes. The temp file is deleted
    once the response has been sent."""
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
def download_gallery_all():
    """Download every job output in the gallery as one ZIP (job-prefixed arcnames)."""
    entries = []
    for job in db.list_jobs(1000, user_id=auth.current_user_id.get()):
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
        uid = auth.current_user_id.get()
        if uid is not None and job.get("user_id") != uid:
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
    _visible_job(job_id)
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
    return {"sessions": agent.list_sessions(user_id=auth.current_user_id.get())}


@app.post("/api/antwan/sessions", status_code=201)
@app.post("/api/oris/sessions", status_code=201)
@app.post("/api/agent/sessions", status_code=201)
def agent_create_session(
    payload: dict | None = None, x_api_key: str | None = Header(default=None)
):
    _check_key(x_api_key)
    return agent.create_session(
        title=(payload or {}).get("title", ""),
        user_id=auth.current_user_id.get(),
    )


@app.get("/api/antwan/sessions/{session_id}")
@app.get("/api/oris/sessions/{session_id}")
@app.get("/api/agent/sessions/{session_id}")
def agent_get_session(session_id: str):
    return _visible_session(session_id)


@app.delete("/api/antwan/sessions/{session_id}", status_code=204)
@app.delete("/api/oris/sessions/{session_id}", status_code=204)
@app.delete("/api/agent/sessions/{session_id}", status_code=204)
def agent_delete_session(session_id: str, x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    _visible_session(session_id)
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
):
    _check_key(x_api_key)
    _visible_session(session_id)
    _uid = auth.current_user_id.get()
    if _uid is not None:
        _check_quota("oris", _uid)
    if not message.strip() and not files:
        raise HTTPException(422, "message is empty")
    if len(message) > 20_000:
        raise HTTPException(422, "message is too long (max 20000 characters)")
    if len(context or "") > 100_000:
        raise HTTPException(413, "context is too large (max 100000 characters)")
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
):
    """Streaming twin of agent_send_message: SSE `data:` frames as Oris works —
    {"type": "thought"|"tool"|"final"|"done"|"error", ...}. The blocking chat
    runs in a thread; its events bridge back via call_soon_threadsafe."""
    _check_key(x_api_key)
    _visible_session(session_id)
    _uid = auth.current_user_id.get()
    if _uid is not None:
        _check_quota("oris", _uid)
    if not message.strip() and not files:
        raise HTTPException(422, "message is empty")
    if len(message) > 20_000:
        raise HTTPException(422, "message is too long (max 20000 characters)")
    if len(context or "") > 100_000:
        raise HTTPException(413, "context is too large (max 100000 characters)")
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
def _instance_scope(x_instance_id: str | None) -> str:
    return (
        "".join(ch for ch in (x_instance_id or "") if ch.isalnum() or ch in "_-")
        or "default"
    )


@app.get("/api/nodes/kinds")
def nodes_kinds():
    from . import nodes

    return {"kinds": nodes.KINDS, "max_blocks": nodes.MAX_BLOCKS}


@app.post("/api/nodes/check")
def nodes_check(
    payload: dict = Body(...), x_api_key: str | None = Header(default=None)
):
    from . import nodes

    _check_key(x_api_key)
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
    _check_key(x_api_key)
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

    _check_key(x_api_key)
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
    _check_key(x_api_key)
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
    _check_key(x_api_key)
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

    _check_key(x_api_key)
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
    _check_key(x_api_key)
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

    _check_key(x_api_key)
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
    _check_key(x_api_key)
    _visible_session(session_id)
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
    _check_key(x_api_key)
    _visible_session(session_id)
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


# --- Search discovery: robots.txt + live sitemap -------------------------
# Public pages (/, /offering, /showcase, /pricing, shared /s/<id>) are the
# indexable surface; the studio shell and API stay out of search results.


def _site_origin(request: Request) -> str:
    """Absolute origin for sitemap/robots URLs (ANTWAN_SITE_URL wins)."""
    return config.SITE_URL.rstrip("/") or str(request.base_url).rstrip("/")


@app.get("/robots.txt")
def robots_txt(request: Request):
    origin = _site_origin(request)
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /api/",
        "Disallow: /oris",
        "Disallow: /create",
        "Disallow: /jobs",
        "Disallow: /gallery",
        "Disallow: /flow",
        "Disallow: /setup",
        "Disallow: /reset-password",
        "Disallow: /verify-email",
        f"Sitemap: {origin}/sitemap.xml",
        "",
    ]
    return Response("\n".join(lines), media_type="text/plain")


@app.get("/sitemap.xml")
def sitemap_xml(request: Request):
    from xml.sax.saxutils import escape as xml_escape

    origin = _site_origin(request)
    today = datetime.now(timezone.utc).date().isoformat()
    entries: list[tuple[str, str, str | None, str]] = [
        ("/", "1.0", "weekly", today),
        ("/offering", "0.9", "weekly", today),
        ("/showcase", "0.9", "daily", today),
        ("/pricing", "0.8", "monthly", today),
    ]
    # Shared, finished videos (the only public per-item pages). Capped so
    # a huge wall cannot bloat every crawl.
    for job in db.get_public_jobs(500):
        lastmod = (job.get("created_at") or today)[:10]
        entries.append((f"/s/{job['id']}", "0.7", None, lastmod))
    urls = []
    for path, priority, changefreq, lastmod in entries:
        loc = xml_escape(origin + path)
        freq = f"<changefreq>{changefreq}</changefreq>" if changefreq else ""
        urls.append(
            f"  <url><loc>{loc}</loc><lastmod>{lastmod}</lastmod>"
            f"{freq}<priority>{priority}</priority></url>"
        )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(urls)
        + "\n</urlset>\n"
    )
    return Response(body, media_type="application/xml")


# Serve the static frontend at / (mounted last so /api/* wins)
from starlette.exceptions import HTTPException as _StarletteHTTPException  # noqa: E402


# --- Social-share meta for public pages -----------------------------------
# Link unfurlers (X/Discord/Telegram/WhatsApp) and search crawlers do not
# run JavaScript, so public pages get their OpenGraph/Twitter/JSON-LD tags
# injected into index.html on the server. Studio routes are untouched.
# (The video models themselves belong to their makers — Antwan pages
# present Antwan's offering, never the models as ours.)

_SOCIAL_GENERIC = {
    "title": "Antwan — AI video studio",
    "description": (
        "Create, recreate and edit videos with Wan 2.2, MiniMax H3, LTX "
        "and more — on your own GPU or a free Colab GPU. No per-second "
        "credit meter."
    ),
    "type": "website",
    "video": None,
    "video_type": None,
    "image": None,
    "ld": None,
}


def _meta_text(value: str, limit: int) -> str:
    text = " ".join(str(value or "").split())  # one line, no control junk
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _social_meta_for(path: str, origin: str) -> dict | None:
    """Meta for a public page path ("/s/…", "/offering", …); None elsewhere.

    Only shared, finished jobs contribute video/prompt data — an unshared
    or unknown id falls back to the generic site card (no leaks).
    """
    from urllib.parse import quote

    if path.startswith("/s/"):
        meta = dict(_SOCIAL_GENERIC)
        job = db.get_public_job(path[3:])
        if job:
            view = _showcase_job(job)
            prompt = _meta_text(view["prompt"] or "Untitled video", 120)
            model = view.get("model_name") or "Antwan"
            meta["title"] = f"{prompt} — made with {model}"
            meta["description"] = _meta_text(
                f"{view['prompt']} Made with {model} in Antwan, the AI video studio.",
                300,
            )
            meta["type"] = "video.other"
            if view.get("poster"):
                meta["image"] = (
                    f"{origin}/api/public/jobs/{job['id']}/files/"
                    f"{quote(view['poster'])}"
                )
            for name in view["outputs"]:
                if name.lower().endswith((".mp4", ".webm", ".mov")):
                    url = f"{origin}/api/public/jobs/{job['id']}/files/{quote(name)}"
                    meta["video"] = url
                    meta["video_type"] = mimetypes.guess_type(name)[0] or "video/mp4"
                    meta["ld"] = {
                        "@context": "https://schema.org",
                        "@type": "VideoObject",
                        "name": prompt,
                        "description": meta["description"],
                        "uploadDate": view.get("created_at") or "",
                        "contentUrl": url,
                    }
                    if meta.get("image"):
                        meta["ld"]["thumbnailUrl"] = meta["image"]
                    break
        return meta
    if path == "/offering":
        meta = dict(_SOCIAL_GENERIC)
        meta["title"] = "The Antwan offering — AI video studio"
        meta["description"] = (
            "One studio for text-to-video, image-to-video and video "
            "recreate: Oris plans your shots, WanGP engines render on "
            "a GPU you control, and nothing is public unless you "
            "share it."
        )
        return meta
    if path == "/showcase":
        meta = dict(_SOCIAL_GENERIC)
        meta["title"] = "Showcase — Made with Antwan"
        meta["description"] = (
            "Fresh videos created and shared by the Antwan community — "
            "hover to preview, open to watch."
        )
        return meta
    if path == "/pricing":
        meta = dict(_SOCIAL_GENERIC)
        meta["title"] = "Pricing — Antwan"
        meta["description"] = (
            "Free tier plus Pro, counted in videos per day — no "
            "per-second credit meter. Self-hosted installs run on your "
            "own GPU for free."
        )
        return meta
    return None


def _inject_social_meta(html_text: str, meta: dict, origin: str, path: str) -> str:
    """Swap the document title + OG/Twitter tags and add VideoObject JSON-LD.

    All user-controlled strings are attribute-escaped; any failure leaves
    the original HTML untouched (the caller falls back to plain serving).
    """
    import html as _html

    def esc(v: str) -> str:
        return _html.escape(_meta_text(v, 600), quote=True)

    title_e = esc(meta["title"])
    html_text = re.sub(
        r"<title>.*?</title>",
        f"<title>{title_e}</title>",
        html_text,
        count=1,
        flags=re.S,
    )
    # Drop any static defaults so the injected set is the only voice.
    html_text = re.sub(r'<meta[^>]*property="og:[^>]*>', "", html_text, flags=re.I)
    html_text = re.sub(
        r'<meta[^>]*name="(?:twitter|description)[^>]*>', "", html_text, flags=re.I
    )
    tags = [
        f'<meta name="description" content="{esc(meta["description"])}">',
        f'<meta property="og:type" content="{esc(meta["type"])}">',
        f'<meta property="og:title" content="{title_e}">',
        f'<meta property="og:description" content="{esc(meta["description"])}">',
        f'<meta property="og:url" content="{esc(origin + path)}">',
        '<meta property="og:site_name" content="Antwan">',
    ]
    if meta.get("video"):
        v = esc(meta["video"])
        tags.append(f'<meta property="og:video" content="{v}">')
        tags.append(f'<meta property="og:video:secure_url" content="{v}">')
        if meta.get("video_type"):
            tags.append(
                f'<meta property="og:video:type" content="{esc(meta["video_type"])}">'
            )
    if meta.get("image"):
        tags.append(f'<meta property="og:image" content="{esc(meta["image"])}">')
    card = (
        "player"
        if meta.get("video")
        else ("summary_large_image" if meta.get("image") else "summary")
    )
    tags.append(f'<meta name="twitter:card" content="{card}">')
    tags.append(f'<meta name="twitter:title" content="{title_e}">')
    tags.append(
        f'<meta name="twitter:description" content="{esc(meta["description"])}">'
    )
    if meta.get("image"):
        tags.append(f'<meta name="twitter:image" content="{esc(meta["image"])}">')
    if meta.get("video"):
        v = esc(meta["video"])
        tags.append(f'<meta name="twitter:player" content="{v}">')
        tags.append(f'<meta name="twitter:player:stream" content="{v}">')
        if meta.get("video_type"):
            tags.append(
                f'<meta name="twitter:player:stream:content_type" '
                f'content="{esc(meta["video_type"])}">'
            )
    if meta.get("ld"):
        ld = json.dumps(meta["ld"], ensure_ascii=False).replace("</", "<\\/")
        tags.append(f'<script type="application/ld+json">{ld}</script>')
    block = "\n".join(tags)
    return html_text.replace("</head>", f"{block}\n</head>", 1)


class _SPAFiles(StaticFiles):
    """Serve the built React app. Client routes (/jobs, /flow, ...) fall back to
    index.html; unknown /api paths and asset-looking paths stay real 404s.
    Public pages (/s/…, /offering, /showcase, /pricing) additionally get
    server-injected social meta so link unfurlers see real previews."""

    async def get_response(self, path: str, scope):  # type: ignore[override]
        try:
            return await super().get_response(path, scope)
        except _StarletteHTTPException as exc:
            if exc.status_code != 404 or path.startswith("api") or Path(path).suffix:
                raise
            page_path = "/" + path.lstrip("/")
            try:
                headers = {
                    k.decode("latin-1").lower(): v.decode("latin-1")
                    for k, v in scope.get("headers", [])
                }
                origin = config.SITE_URL.rstrip("/") or (
                    f"{scope.get('scheme', 'http')}://{headers.get('host', 'localhost')}"
                )
                meta = _social_meta_for(page_path, origin)
                if meta is not None:
                    html_text = (FRONTEND_DIR / "index.html").read_text(
                        encoding="utf-8"
                    )
                    body = _inject_social_meta(html_text, meta, origin, page_path)
                    return Response(body, media_type="text/html")
            except Exception:
                pass  # meta is best-effort: never break page serving
            return await super().get_response("index.html", scope)


if FRONTEND_DIR.is_dir():
    app.mount("/", _SPAFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
