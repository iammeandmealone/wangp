"""colab/ollama_gate.py: the token gate in front of Ollama.

Runs the real gate against a fake upstream on localhost — no Ollama, no network.
"""

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "colab"))

import ollama_gate as og  # noqa: E402

TOKEN = "s3cret-token"


class _Upstream(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        _Upstream.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        out = b'{"model":"llama3.1","done":false}\n{"done":true}\n'
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        self.wfile.write(out)


@pytest.fixture()
def upstream():
    _Upstream.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


@pytest.fixture()
def gate(upstream):
    srv = og.build_server(0, upstream, TOKEN, host="127.0.0.1")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _post(url, payload, auth=None):
    headers = {"Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = auth
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
    return urllib.request.urlopen(req, timeout=10)


def test_token_ok_requires_exact_bearer_token():
    assert og.token_ok(f"Bearer {TOKEN}", TOKEN)
    assert og.token_ok(f"bearer {TOKEN}", TOKEN)
    assert not og.token_ok(f"Bearer {TOKEN}x", TOKEN)
    assert not og.token_ok(f"Basic {TOKEN}", TOKEN)
    assert not og.token_ok(TOKEN, TOKEN)  # scheme is required
    assert not og.token_ok(None, TOKEN)
    assert not og.token_ok("Bearer ", TOKEN)
    assert not og.token_ok(f"Bearer {TOKEN}", "")  # empty configured token never matches


def test_gate_refuses_to_start_without_token(upstream):
    with pytest.raises(SystemExit):
        og.build_server(0, upstream, "")


def test_request_without_token_is_rejected_and_never_reaches_ollama(gate, upstream):
    with pytest.raises(urllib.error.HTTPError) as err:
        _post(gate + "/v1/chat/completions", {"model": "x"})
    assert err.value.code == 401
    assert err.value.headers.get("WWW-Authenticate", "").startswith("Bearer")
    assert _Upstream.seen == []


def test_authorized_request_streams_through_and_token_is_not_forwarded(gate):
    resp = _post(gate + "/v1/chat/completions", {"model": "llama3.1"}, auth=f"Bearer {TOKEN}")
    assert resp.status == 200
    lines = resp.read().decode().splitlines()
    assert json.loads(lines[-1]) == {"done": True}  # whole NDJSON stream arrives
    (seen,) = _Upstream.seen
    assert seen["path"] == "/v1/chat/completions"
    assert seen["auth"] is None  # the gate's token never reaches Ollama
    assert json.loads(seen["body"]) == {"model": "llama3.1"}


def test_oversize_body_is_refused_before_forwarding(upstream):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), og.make_handler(upstream, TOKEN, max_body=16))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/api/generate"
        with pytest.raises(urllib.error.HTTPError) as err:
            _post(url, {"prompt": "x" * 100}, auth=f"Bearer {TOKEN}")
        assert err.value.code == 413
        assert _Upstream.seen == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_unreachable_ollama_reports_502():
    dead = "http://127.0.0.1:9"  # nothing listens on the discard port
    srv = og.build_server(0, dead, TOKEN, host="127.0.0.1")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/api/tags"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {TOKEN}"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=10)
        assert err.value.code == 502
    finally:
        srv.shutdown()
        srv.server_close()
