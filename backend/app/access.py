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


# Set by ApiKeyGate on the request scope: True when this request carried the
# key (or a valid media-session cookie), or when the studio has no key at all.
AUTH_STATE_KEY = "wangp_authenticated"


def _record(scope: Scope, ok: bool) -> None:
    scope.setdefault("state", {})[AUTH_STATE_KEY] = bool(ok)


def request_authenticated(request: Request, default: bool = True) -> bool:
    """Whether ApiKeyGate authorized this request (``default`` when unset)."""
    return bool(getattr(request.state, AUTH_STATE_KEY, default))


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
    """Pure ASGI middleware: 401 for /api/* without a valid key.

    It also records the outcome on the request scope
    (``scope["state"][AUTH_STATE_KEY]``) so a route can serve a reduced body
    to anonymous callers instead of guessing — ``/api/health`` uses it to stay
    a public liveness probe while keeping its diagnostics behind the key.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not config.API_KEY:
            # Open studio (no key configured): every caller is authorized.
            _record(scope, True)
            await self.app(scope, receive, send)
            return
        if not path.startswith("/api/"):
            # The SPA itself is public; its routes answer 401 on their own.
            _record(scope, True)
            await self.app(scope, receive, send)
            return
        ok = authorized(Request(scope))
        _record(scope, ok)
        if ok or path in OPEN_PATHS:
            # Open paths still run for anonymous callers, but the route can
            # see that they are anonymous and answer without diagnostics.
            await self.app(scope, receive, send)
            return
        response = JSONResponse({"detail": _DENIED}, status_code=401)
        await response(scope, receive, send)
