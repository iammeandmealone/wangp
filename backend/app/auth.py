"""SaaS core auth: user accounts, password hashing, bearer tokens.

Opt-in via ANTWAN_REQUIRE_AUTH (config.REQUIRE_AUTH): when off, nothing
changes for single-tenant self-hosted installs — the middleware only
*parses* a token if one is sent, so jobs/sessions can still be stamped
with an owner ahead of enforcement. The legacy shared API key
(WANGP_API_KEY) keeps working as a service bypass in both modes.

Tokens are stateless HMAC-signed strings (stdlib only):
v1.<user_id>.<expiry>.<hex signature>, 30-day TTL. Rotating
ANTWAN_AUTH_SECRET invalidates outstanding tokens. (Phase 1: a deleted
user's token still verifies until expiry; /api/auth/me re-checks the row.)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
import secrets
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone

from . import config, db

current_user_id: ContextVar[int | None] = ContextVar("antwan_user_id", default=None)
current_is_service: ContextVar[bool] = ContextVar("antwan_is_service", default=False)

_ITERATIONS = 240_000
_DUMMY_HASH: str | None = None  # built lazily; login timing equalization


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return "pbkdf2_sha256${}${}${}".format(
        _ITERATIONS, base64.b64encode(salt).decode(), base64.b64encode(dk).decode()
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_b64, dk_b64 = stored.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), base64.b64decode(salt_b64), int(iters)
        )
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


def _dummy_hash() -> str:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password("not-a-real-password")
    return _DUMMY_HASH


def authenticate(email: str, password: str) -> dict | None:
    """User row on valid credentials, else None (timing-equalized)."""
    user = db.user_by_email(email or "")
    stored = user["password_hash"] if user else _dummy_hash()
    ok = verify_password(password or "", stored)
    if user and ok and not user.get("is_disabled"):
        if config.REQUIRE_VERIFIED_EMAIL and not user.get("is_verified"):
            return None
        return user
    return None


def _sign(payload: str) -> str:
    return hmac.new(
        config.AUTH_SECRET.encode(), payload.encode(), hashlib.sha256
    ).hexdigest()


def issue_token(user_id: int) -> str:
    now = int(time.time())
    exp = now + int(config.AUTH_TOKEN_TTL_SECONDS)
    payload = f"v2.{user_id}.{now}.{exp}"
    return f"{payload}.{_sign(payload)}"


def parse_token(token: str) -> tuple[int, int | None] | None:
    """(user_id, issued_at|None) for a valid token; v1 tokens (pre-iat)
    parse with issued_at None and are accepted for backwards compatibility."""
    try:
        parts = token.split(".")
        if parts[0] == "v2":
            _version, uid, iat, exp, sig = parts
            payload = f"v2.{uid}.{iat}.{exp}"
            issued_at: int | None = int(iat)
        elif parts[0] == "v1":
            _version, uid, exp, sig = parts
            payload = f"v1.{uid}.{exp}"
            issued_at = None
        else:
            return None
        if not hmac.compare_digest(sig, _sign(payload)):
            return None
        if int(exp) < int(time.time()):
            return None
        return int(uid), issued_at
    except Exception:
        return None


def verify_token(token: str) -> int | None:
    parsed = parse_token(token)
    return parsed[0] if parsed else None


def _iso_to_ts(value: str) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp()
    except Exception:
        return None


def registration_open() -> bool:
    """Sign-ups allowed unless ANTWAN_ALLOW_REGISTRATION=0 — except the
    bootstrap case: with zero accounts, the first registration (instance
    admin) is always allowed so a fresh instance is never locked out."""
    return bool(config.ALLOW_REGISTRATION) or db.count_users() == 0


def public_user(user: dict) -> dict:
    return {
        "id": user["id"],
        "email": user["email"],
        "is_admin": bool(user.get("is_admin")),
        "is_verified": bool(user.get("is_verified")),
    }


RESET_TTL_SECONDS = 3600


def _hash_reset_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_reset_token(email: str) -> str | None:
    """Mint a single-use reset token (stored hashed, 1h expiry).

    Returns None for unknown/disabled emails so callers cannot enumerate
    accounts. Delivery is the caller's job (email transport is not wired
    yet); the plaintext token is returned for that transport."""
    user = db.user_by_email(email or "")
    if not user or user.get("is_disabled"):
        return None
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(seconds=RESET_TTL_SECONDS)
    db.store_password_reset(user["id"], _hash_reset_token(token), expires.isoformat())
    return token


def consume_reset_token(token: str, new_password: str) -> int | None:
    """Set a new password if the token is live; the token is single-use.
    Returns the user_id (truthy) or None — callers audit the actor."""
    uid = db.consume_password_reset(_hash_reset_token(token or ""))
    if uid is None:
        return None
    db.set_password_hash(uid, hash_password(new_password))
    return uid


VERIFY_TTL_SECONDS = 24 * 3600


def create_verification_token(user_id: int) -> str | None:
    """Mint a single-use email-verification token (stored hashed, 24h).

    None when the user is missing or already verified."""
    user = db.user_by_id(user_id)
    if not user or user.get("is_verified"):
        return None
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(seconds=VERIFY_TTL_SECONDS)
    db.store_verification_token(user_id, _hash_reset_token(token), expires.isoformat())
    return token


def consume_verification_token(token: str) -> int | None:
    """Mark the token's user verified if the token is live; single-use.
    Returns the user_id (truthy) or None — callers audit the actor."""
    uid = db.consume_verification_token(_hash_reset_token(token or ""))
    if uid is None:
        return None
    db.set_user_verified(uid)
    return uid


def verification_token_for_email(email: str) -> str | None:
    """Mint a verification token by email (resend flow); None when the
    account is unknown, disabled, or already verified — the endpoint
    answers identically in every case (no enumeration)."""
    user = db.user_by_email(email or "")
    if not user or user.get("is_disabled") or user.get("is_verified"):
        return None
    return create_verification_token(user["id"])


# Brute-force throttle for the public auth endpoints: per-route,
# per-account sliding window over (route, email). In-process only —
# correct for the single-instance deployment shape; a multi-instance
# deployment should move this to shared storage.
RATE_WINDOW_SECONDS = 60
RATE_LIMITS = {
    "login": 10,
    "register": 5,
    "forgot-password": 5,
    "resend-verification": 5,
    "change-password": 5,
    "change-email": 5,
}
_rate_hits: dict[str, list[float]] = {}


def rate_limited(route: str, email: str) -> bool:
    """True when this (route, email) exceeded its per-minute budget.
    Every check counts as an attempt, success or failure."""
    limit = RATE_LIMITS.get(route)
    if not limit:
        return False
    bucket = f"{route}:{(email or '').strip().lower()}"
    now = time.time()
    hits = [t for t in _rate_hits.get(bucket, []) if t > now - RATE_WINDOW_SECONDS]
    if len(hits) >= limit:
        _rate_hits[bucket] = hits
        return True
    hits.append(now)
    _rate_hits[bucket] = hits
    return False


# Paths reachable without identity even when REQUIRE_AUTH is on.
PUBLIC_PATHS = frozenset(
    {
        "/api/health",
        "/api/auth/register",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/forgot-password",
        "/api/auth/reset-password",
        "/api/auth/verify-email",
        "/api/auth/resend-verification",
        "/api/billing/plans",
        "/api/billing/webhook",
    }
)


class SaaSAuthMiddleware:
    """Pure-ASGI middleware: parse identity into ContextVars; when
    REQUIRE_AUTH is on, reject unauthenticated /api calls with 401.
    The WANGP_API_KEY service key bypasses both modes."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers") or []
        }
        is_service = bool(config.API_KEY) and (
            headers.get("x-api-key", "") == config.API_KEY
        )
        user_id = None
        issued_at = None
        if not is_service:
            authz = headers.get("authorization", "")
            if authz.lower().startswith("bearer "):
                parsed = parse_token(authz[7:].strip())
                if parsed:
                    user_id, issued_at = parsed
        if user_id is not None:
            user = db.user_by_id(user_id)
            if not user or user.get("is_disabled"):
                user_id = None  # deleted/disabled: token stops working now
            elif issued_at is not None and user.get("password_changed_at"):
                # Tokens minted before the last password change are revoked
                # (second granularity: same-second tokens survive).
                changed = _iso_to_ts(user["password_changed_at"])
                if changed is not None and issued_at < int(changed):
                    user_id = None
        if (
            config.REQUIRE_AUTH
            and path.startswith("/api/")
            and path not in PUBLIC_PATHS
            and not path.startswith("/api/public/")
            and not is_service
            and user_id is None
        ):
            body = b'{"detail":"Authentication required"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        [b"content-type", b"application/json"],
                        [b"content-length", str(len(body)).encode()],
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        t_uid = current_user_id.set(user_id)
        t_svc = current_is_service.set(is_service)
        try:
            await self.app(scope, receive, send)
        finally:
            current_user_id.reset(t_uid)
            current_is_service.reset(t_svc)
