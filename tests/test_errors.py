"""Unified API error responses: shape, request ids, and no leaked internals."""

import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import errors  # noqa: E402


def _app() -> FastAPI:
    app = FastAPI()
    errors.install(app)

    @app.get("/missing")
    def missing():
        raise HTTPException(404, "job not found")

    @app.get("/locked", response_model=None)
    def locked():
        raise HTTPException(
            401, "Missing/invalid X-API-Key", headers={"WWW-Authenticate": "ApiKey"}
        )

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret db password is hunter2")

    @app.get("/n")
    def needs_int(n: int):
        return {"n": n}

    return app


def _client() -> TestClient:
    return TestClient(_app(), raise_server_exceptions=False)


def test_http_error_has_detail_and_structured_error():
    res = _client().get("/missing")
    body = res.json()
    assert res.status_code == 404
    assert body["detail"] == "job not found"
    assert body["error"]["code"] == "not_found"
    assert body["error"]["status"] == 404
    assert body["error"]["request_id"] == res.headers["X-Request-ID"]


def test_http_error_keeps_its_headers():
    res = _client().get("/locked")
    assert res.status_code == 401
    assert res.headers["WWW-Authenticate"] == "ApiKey"
    assert res.json()["error"]["code"] == "unauthorized"


def test_validation_error_lists_fields():
    res = _client().get("/n", params={"n": "abc"})
    body = res.json()
    assert res.status_code == 422
    assert body["error"]["code"] == "invalid_request"
    assert body["error"]["fields"][0]["loc"] == "query.n"
    assert "n:" in body["detail"]


def test_unexpected_error_is_generic_and_leaks_nothing():
    res = _client().get("/boom")
    text = res.text
    assert res.status_code == 500
    assert res.json()["error"]["code"] == "internal_error"
    assert "hunter2" not in text
    assert "RuntimeError" not in text
    assert res.json()["error"]["request_id"] == res.headers["X-Request-ID"]


def test_safe_request_id_is_echoed_and_unsafe_one_replaced():
    client = _client()
    assert (
        client.get("/missing", headers={"X-Request-ID": "trace-42"}).headers[
            "X-Request-ID"
        ]
        == "trace-42"
    )
    replaced = client.get(
        "/missing", headers={"X-Request-ID": "bad id with spaces!"}
    ).headers["X-Request-ID"]
    assert replaced != "bad id with spaces!" and len(replaced) == 32


# --------------------------------------------------------------------------- #
# Request-body size limit (BodyLimitMiddleware): declared Content-Length is
# rejected before the app runs; chunked bodies are counted as they stream.
# --------------------------------------------------------------------------- #
def _echo_app(limit: int, reached: list) -> FastAPI:
    app = FastAPI()
    app.add_middleware(errors.BodyLimitMiddleware, limit_bytes=limit)

    @app.post("/api/echo")
    async def echo(request: Request):
        body = await request.body()  # record only on completion
        reached.append("api")
        return {"len": len(body)}

    @app.post("/other")
    async def other(request: Request):
        body = await request.body()  # record only on completion
        reached.append("other")
        return {"len": len(body)}

    @app.get("/api/echo")
    async def echo_get(request: Request):
        body = await request.body()
        reached.append("get")
        return {"len": len(body)}

    return app


def test_body_limit_declared_oversize_rejected_before_app():
    reached: list = []
    client = TestClient(_echo_app(10, reached), raise_server_exceptions=False)
    res = client.post("/api/echo", content=b"x" * 100)
    assert res.status_code == 413, res.text
    body = res.json()
    assert body["detail"] == "request body is too large (max 10 bytes)"
    assert body["error"]["code"] == "payload_too_large"
    assert reached == []  # downstream never ran


def test_body_limit_chunked_oversize_aborts_stream():
    reached: list = []
    client = TestClient(_echo_app(10, reached), raise_server_exceptions=False)
    chunks = (b"x" * 50 for _ in range(4))  # no Content-Length -> chunked
    res = client.post("/api/echo", content=chunks)
    assert res.status_code == 413, res.text
    assert reached == []  # aborted mid-stream; endpoint never completed


def test_body_limit_allows_small_and_out_of_scope():
    reached: list = []
    client = TestClient(_echo_app(10, reached), raise_server_exceptions=False)
    assert client.post("/api/echo", content=b"12345").json() == {"len": 5}
    assert client.post("/other", content=b"x" * 100).json() == {"len": 100}
    assert client.request("GET", "/api/echo", content=b"x" * 100).json() == {"len": 100}
    assert reached == ["api", "other", "get"]


def test_installed_body_limit_uses_standard_shape_and_request_id(monkeypatch):
    from backend.app import config as app_config

    app = FastAPI()
    errors.install(app)

    @app.post("/api/echo")
    async def echo(request: Request):
        return {"len": len(await request.body())}

    monkeypatch.setattr(app_config, "MAX_UPLOAD_MB", 0)  # cap = 0 + 16 MiB slack
    client = TestClient(app, raise_server_exceptions=False)
    assert client.post("/api/echo", content=b"hi").json() == {"len": 2}
    res = client.post("/api/echo", content=b"x" * (17 * 1024 * 1024))
    assert res.status_code == 413, res.text[:200]
    assert res.json()["error"]["code"] == "payload_too_large"
    assert res.headers.get("x-request-id")  # request-id middleware still wraps it
