"""Studio access control (WANGP_API_KEY).

Every /api/* route requires the shared key in the X-API-Key header, except
the public health probe (it reports `auth_required` so the UI knows to ask).
This is enforced by one ASGI middleware, so a route added later is protected
by default instead of depending on someone remembering a per-route check.

Browser media (<video src>, <img>, <a href> downloads) cannot send custom
headers. For those, POST /api/session exchanges the key for an HttpOnly
cookie that holds an HMAC of the key, never the key itself. The cookie is
honoured for GET requests only, and is SameSite=Strict so other sites cannot
make the browser send it. State-changing routes always need the header.
"""

from __future__ import annotations

import hashlib
import hmac

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from . import config

SESSION_COOKIE = "wangp_session"
OPEN_PATHS = frozenset({"/api/health"})
_MAX_AGE_SECONDS = 12 * 60 * 60
_DENIED = "Missing/invalid X-API-Key"


def _digest(value: str) -> str:
    return hmac.new(value.encode("utf-8"), b"wangp-session-v1", hashlib.sha256).hexdigest()


def session_token(key: str | None = None) -> str:
    """Cookie value for the configured (or given) key. Not reversible to it."""
    return _digest(key if key is not None else config.API_KEY)


def header_ok(value: str | None) -> bool:
    """Constant-time check of an X-API-Key value against the configured key."""
    if not config.API_KEY:
        return True
    return value is not None and hmac.compare_digest(
        value.encode("utf-8"), config.API_KEY.encode("utf-8")
    )


def _cookie_ok(request: Request) -> bool:
    if request.method not in ("GET", "HEAD"):
        return False
    cookie = request.cookies.get(SESSION_COOKIE)
    return bool(cookie) and hmac.compare_digest(cookie, session_token())


def authorized(request: Request) -> bool:
    if not config.API_KEY:
        return True
    return header_ok(request.headers.get("x-api-key")) or _cookie_ok(request)


def set_session_cookie(response: Response, request: Request) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        session_token(),
        max_age=_MAX_AGE_SECONDS,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path="/",
    )


class ApiKeyGate:
    """Pure ASGI middleware: 401 for /api/* without a valid key."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not config.API_KEY:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not path.startswith("/api/") or path in OPEN_PATHS:
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        if authorized(request):
            await self.app(scope, receive, send)
            return
        response = JSONResponse({"detail": _DENIED}, status_code=401)
        await response(scope, receive, send)
