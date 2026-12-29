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
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("antwan.errors")

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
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


def _body(status: int, message: str, request_id: str, fields: list | None = None) -> dict:
    error = {"code": _code(status), "message": message, "status": status, "request_id": request_id}
    if fields:
        error["fields"] = fields
    return {"detail": message, "error": error}


def _respond(status: int, message: str, request_id: str, fields: list | None = None,
             headers: dict | None = None) -> JSONResponse:
    out = dict(headers or {})
    out["X-Request-ID"] = request_id
    return JSONResponse(_body(status, message, request_id, fields), status_code=status, headers=out)


def _loc(loc) -> str:
    # ("body", "prompt") -> "body.prompt"; drop the first element when it is just "body"/"query"
    parts = [str(p) for p in loc]
    return ".".join(parts)


def _validation_fields(exc: RequestValidationError) -> list[dict]:
    return [{"loc": _loc(err.get("loc", ())), "msg": str(err.get("msg", "invalid value"))}
            for err in exc.errors()]


def _summary(fields: list[dict]) -> str:
    if not fields:
        return "The request is not valid."
    first = fields[0]
    name = first["loc"].split(".")[-1] if first["loc"] else "request"
    more = f" (+{len(fields) - 1} more)" if len(fields) > 1 else ""
    return f"{name}: {first['msg']}{more}"


def install(app: FastAPI) -> None:
    """Attach the request-id middleware and the three exception handlers."""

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
        message = exc.detail if isinstance(exc.detail, str) and exc.detail else _code(exc.status_code).replace("_", " ")
        if exc.status_code >= 500:
            log.error("HTTP %s on %s %s [%s]: %s", exc.status_code, request.method, request.url.path, rid, message)
        return _respond(exc.status_code, str(message), rid, headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        rid = current_request_id()
        fields = _validation_fields(exc)
        return _respond(422, _summary(fields), rid, fields=fields)

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):
        rid = current_request_id()
        log.exception("Unhandled %s on %s %s [%s]", type(exc).__name__, request.method, request.url.path, rid)
        return _respond(500, GENERIC_500, rid)
