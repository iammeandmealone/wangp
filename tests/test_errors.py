"""Unified API error responses: shape, request ids, and no leaked internals."""
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException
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
        raise HTTPException(401, "Missing/invalid X-API-Key", headers={"WWW-Authenticate": "ApiKey"})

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
    assert client.get("/missing", headers={"X-Request-ID": "trace-42"}).headers["X-Request-ID"] == "trace-42"
    replaced = client.get("/missing", headers={"X-Request-ID": "bad id with spaces!"}).headers["X-Request-ID"]
    assert replaced != "bad id with spaces!" and len(replaced) == 32
