"""One error shape for the whole API.

Every error response is JSON:

    {
      "detail": "Readable message",            # kept: the UI and older clients read this
      "error": {
        "code": "not_found",                   # stable, machine-readable
        "message": "Readable message",
        "status": 404,
        "request_id": "3f9c…",                 # matches the X-Request-ID header and server logs
        "fields": [{"loc": "body.prompt", "msg": "..."}]   # validation errors only
      }
    }

Unexpected exceptions become a 500 with a generic message. The traceback goes
to the server log under the same request id; it never reaches the client.
"""

from __future__ import annotations

import contextvars
import logging
import re
import uuid

from fastapi import FastAPI, Request

from . import config
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("antwan.errors")

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "request_id", default="-"
)
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

CODE_BY_STATUS = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "invalid_request",
    429: "rate_limited",
    500: "internal_error",
    502: "upstream_error",
    503: "unavailable",
    504: "upstream_timeout",
}

GENERIC_500 = "Something went wrong on the server. Try again; if it keeps happening, check the server log."


def current_request_id() -> str:
    return _request_id.get()


def _code(status: int) -> str:
    return CODE_BY_STATUS.get(status, "error" if status < 500 else "internal_error")


def _body(
    status: int, message: str, request_id: str, fields: list | None = None
) -> dict:
    error = {
        "code": _code(status),
        "message": message,
        "status": status,
        "request_id": request_id,
    }
    if fields:
        error["fields"] = fields
    return {"detail": message, "error": error}


def _respond(
    status: int,
    message: str,
    request_id: str,
    fields: list | None = None,
    headers: dict | None = None,
) -> JSONResponse:
    out = dict(headers or {})
    out["X-Request-ID"] = request_id
    return JSONResponse(
        _body(status, message, request_id, fields), status_code=status, headers=out
    )


def _loc(loc) -> str:
    # ("body", "prompt") -> "body.prompt"; drop the first element when it is just "body"/"query"
    parts = [str(p) for p in loc]
    return ".".join(parts)


def _validation_fields(exc: RequestValidationError) -> list[dict]:
    return [
        {"loc": _loc(err.get("loc", ())), "msg": str(err.get("msg", "invalid value"))}
        for err in exc.errors()
    ]


def _summary(fields: list[dict]) -> str:
    if not fields:
        return "The request is not valid."
    first = fields[0]
    name = first["loc"].split(".")[-1] if first["loc"] else "request"
    more = f" (+{len(fields) - 1} more)" if len(fields) > 1 else ""
    return f"{name}: {first['msg']}{more}"


def _declared_length(scope) -> int | None:
    for name, value in scope.get("headers") or []:
        if name.lower() == b"content-length":
            try:
                return int(value.decode("latin-1").strip())
            except (ValueError, UnicodeDecodeError):
                return None
    return None


class BodyLimitMiddleware:
    """Pure-ASGI request-body size cap for mutating /api/ calls.

    Starlette imposes no body limit, and JSON bodies are read fully into
    memory — one giant POST could OOM the server. The largest legitimate
    /api/ bodies are the upload endpoints, whose own per-request totals
    already sit at config.MAX_UPLOAD_MB, so the cap is that plus 16 MiB
    for form fields/overhead. A declared Content-Length over the cap is
    rejected before the app runs; undeclared (chunked) bodies are counted
    as they stream and aborted past the cap. Rejections use the standard
    error shape (413 payload_too_large)."""

    def __init__(self, app, limit_bytes: int | None = None):
        self.app = app
        self._limit = limit_bytes

    def _limit_bytes(self) -> int:
        if self._limit is not None:
            return self._limit
        return config.MAX_UPLOAD_MB * 1024 * 1024 + 16 * 1024 * 1024

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope["method"] not in ("POST", "PUT", "PATCH")
            or not scope.get("path", "").startswith("/api/")
        ):
            await self.app(scope, receive, send)
            return
        limit = self._limit_bytes()
        declared = _declared_length(scope)
        if declared is not None and declared > limit:
            await self._reject(scope, receive, send, limit)
            return

        state = {"seen": 0, "exceeded": False, "started": False}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                state["started"] = True
            await send(message)

        async def receive_wrapper():
            if state["exceeded"]:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                state["seen"] += len(message.get("body") or b"")
                if state["seen"] > limit:
                    state["exceeded"] = True
                    return {"type": "http.disconnect"}
            return message

        try:
            await self.app(scope, receive_wrapper, send_wrapper)
        except Exception:
            if not state["exceeded"]:
                raise  # genuine downstream failure: let the handlers shape it
        if state["exceeded"] and not state["started"]:
            await self._reject(scope, receive, send, limit)

    @staticmethod
    async def _reject(scope, receive, send, limit: int) -> None:
        response = _respond(
            413, f"request body is too large (max {limit} bytes)", current_request_id()
        )
        await response(scope, receive, send)


def install(app: FastAPI) -> None:
    """Attach the body-limit middleware, the request-id middleware, and
    the three exception handlers. (BodyLimit is added first so the
    request-id middleware wraps it: its contextvar + header then apply to
    limit rejections too.)"""
    app.add_middleware(BodyLimitMiddleware)

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if _SAFE_ID.match(incoming or "") else uuid.uuid4().hex
        token = _request_id.set(rid)
        try:
            response = await call_next(request)
        finally:
            _request_id.reset(token)
        response.headers["X-Request-ID"] = rid
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        rid = current_request_id()
        message = (
            exc.detail
            if isinstance(exc.detail, str) and exc.detail
            else _code(exc.status_code).replace("_", " ")
        )
        if exc.status_code >= 500:
            log.error(
                "HTTP %s on %s %s [%s]: %s",
                exc.status_code,
                request.method,
                request.url.path,
                rid,
                message,
            )
        return _respond(
            exc.status_code, str(message), rid, headers=getattr(exc, "headers", None)
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        rid = current_request_id()
        fields = _validation_fields(exc)
        return _respond(422, _summary(fields), rid, fields=fields)

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):
        rid = current_request_id()
        log.exception(
            "Unhandled %s on %s %s [%s]",
            type(exc).__name__,
            request.method,
            request.url.path,
            rid,
        )
        return _respond(500, GENERIC_500, rid)
