"""Bearer-token gate in front of a local Ollama server.

Ollama has no authentication. Put this between a public tunnel (Tailscale
Funnel) and `ollama serve` so that only callers holding the token can reach
it: every request must send `Authorization: Bearer <token>`, otherwise 401.

    OLLAMA_GATE_TOKEN=... python ollama_gate.py --listen-port 11435 \
        --upstream http://127.0.0.1:11434

Notes:
- The token is compared in constant time and is never forwarded upstream.
- Responses stream through unchanged (Ollama streams NDJSON). Each response
  is close-delimited (HTTP/1.0 style), which every HTTP client accepts.
- Request bodies are capped (default 10 MB) so one caller can't exhaust RAM.
- Refuses to start without a token: an open gate is exactly what this avoids.
"""

from __future__ import annotations

import argparse
import hmac
import os
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_UPSTREAM = "http://127.0.0.1:11434"
DEFAULT_MAX_BODY = 10 * 1024 * 1024

# Hop-by-hop headers (RFC 7230 §6.1) must not be passed along.
_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


def token_ok(header_value: str | None, token: str) -> bool:
    """True only for `Bearer <token>` with the exact token (constant-time)."""
    if not token or not header_value:
        return False
    scheme, _, presented = header_value.partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(presented.strip().encode(), token.encode())


def make_handler(upstream: str, token: str, max_body: int = DEFAULT_MAX_BODY):
    upstream = upstream.rstrip("/")

    class GateHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"  # close-delimited responses: streaming-safe
        server_version = "ollama-gate"

        def log_message(self, fmt, *args):  # keep tunnel logs quiet
            return

        def _deny(self, code: int, message: str) -> None:
            body = message.encode()
            self.send_response(code)
            if code == 401:
                self.send_header("WWW-Authenticate", 'Bearer realm="ollama"')
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _forward(self) -> None:
            if not token_ok(self.headers.get("Authorization"), token):
                return self._deny(401, "unauthorized: send Authorization: Bearer <token>\n")

            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._deny(400, "bad Content-Length\n")
            if length < 0:
                return self._deny(400, "bad Content-Length\n")
            if length > max_body:
                return self._deny(413, "request body too large\n")
            body = self.rfile.read(length) if length else None

            headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower() not in _HOP_BY_HOP
                and k.lower() not in ("authorization", "host", "content-length")
            }
            req = urllib.request.Request(
                upstream + self.path, data=body, headers=headers, method=self.command
            )
            try:
                resp = urllib.request.urlopen(req, timeout=600)
                status, source = resp.status, resp
            except urllib.error.HTTPError as exc:  # upstream 4xx/5xx: pass through
                status, source = exc.code, exc
            except (urllib.error.URLError, OSError) as exc:
                return self._deny(502, f"ollama unreachable: {exc.__class__.__name__}\n")

            with source:
                self.send_response(status)
                for k, v in source.headers.items():
                    if k.lower() not in _HOP_BY_HOP and k.lower() != "content-length":
                        self.send_header(k, v)
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    while True:
                        chunk = source.read(8192)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()

        do_GET = do_POST = do_DELETE = do_HEAD = do_PUT = _forward

    return GateHandler


def build_server(listen_port: int, upstream: str, token: str, host: str = "0.0.0.0"):
    if not token:
        raise SystemExit("OLLAMA_GATE_TOKEN is empty: refusing to open an unauthenticated gate.")
    return ThreadingHTTPServer((host, listen_port), make_handler(upstream, token))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--listen-port", type=int, default=11435)
    parser.add_argument("--upstream", default=DEFAULT_UPSTREAM)
    parser.add_argument("--host", default="127.0.0.1", help="bind address (tunnel dials localhost)")
    args = parser.parse_args(argv)
    token = os.environ.get("OLLAMA_GATE_TOKEN", "").strip()
    server = build_server(args.listen_port, args.upstream, token, host=args.host)
    print(f"ollama gate on {args.host}:{args.listen_port} -> {args.upstream} (token required)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
