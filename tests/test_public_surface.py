"""The two edges the browser actually touches first: the public health probe and
the agent profile carried in a chat request.

Both used to leak silently:

* ``/api/health`` is the one unauthenticated /api route, and it returned server
  paths, the LLM base URL and its last error, queue counts and limits to anyone
  who could reach the port.
* the studio UI posts ``{"profile": ...}`` in the chat ``context`` while
  ``oris.handle_message`` only read ``agent_profile``, so every chat silently
  ran as the ``general`` agent — the profile selector in the UI did nothing,
  and an unknown name failed *open* to the full mutating tool set.

Run: python -m pytest tests/test_public_surface.py -q
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")

from fastapi.testclient import TestClient  # noqa: E402
from app import config, oris  # noqa: E402
from app.main import app  # noqa: E402
from app.models_catalog import DEFAULT_MODELS  # noqa: E402

KEY = "test-secret-key-123"

# Fields that must never reach an anonymous caller.
PRIVATE_HEALTH_FIELDS = {
    "wangp_root",
    "queue",
    "limits",
    "mode",
    "tela",
    "scheduler_alive",
    "model",
    "oris",
}


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setattr(config, "API_KEY", KEY)
    # No `with`: skip the lifespan so the background worker can't claim jobs.
    return TestClient(app)


@pytest.fixture
def open_studio(monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "")
    return TestClient(app)


# --------------------------------------------------------------- /api/health


def test_health_is_a_public_probe_that_only_says_what_a_caller_needs(keyed):
    r = keyed.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["auth_required"] is True
    leaked = PRIVATE_HEALTH_FIELDS & set(body)
    assert not leaked, f"anonymous /api/health leaks {sorted(leaked)}"


def test_health_with_the_key_returns_the_diagnostics(keyed):
    body = keyed.get("/api/health", headers={"X-API-Key": KEY}).json()
    assert body["ok"] is True and body["auth_required"] is True
    assert body["wangp_root"] and "queue" in body and "mode" in body
    assert body["model"]["name"] == oris.AGENT_NAME


def test_health_with_the_media_session_cookie_returns_the_diagnostics(keyed):
    """Media tags can only send the cookie, so the cookie must also count."""
    assert keyed.post("/api/session", headers={"X-API-Key": KEY}).status_code in {
        200,
        204,
    }
    body = keyed.get("/api/health").json()  # the client now carries the cookie
    assert "wangp_root" in body and "limits" in body


def test_health_limits_mirror_the_server_config(keyed, monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 7)
    monkeypatch.setattr(config, "MAX_AGENT_UPLOAD_FILES", 3)
    body = keyed.get("/api/health", headers={"X-API-Key": KEY}).json()
    assert body["limits"] == {
        "max_upload_mb": 7,
        "max_job_files": config.MAX_JOB_UPLOAD_FILES,
        "max_agent_files": 3,
        "max_message_chars": config.MAX_MESSAGE_CHARS,
        "max_context_chars": config.MAX_CONTEXT_CHARS,
    }


def test_open_studio_health_is_full(open_studio):
    """With no key configured every caller is authorized, as before."""
    body = open_studio.get("/api/health").json()
    assert body["auth_required"] is False
    assert body["wangp_root"] and "limits" in body


# --------------------------------------------------- chat profile plumbing


@pytest.fixture
def seen_profile(monkeypatch):
    """Capture the profile OrisModel.loop is called with; return a canned reply."""
    seen = {}

    def fake_loop(
        session_id,
        message,
        attachments,
        history,
        context,
        profile="general",
        max_steps=6,
        on_event=None,
        cancel_event=None,
    ):
        seen["profile"] = profile
        seen["context"] = context
        return "ok", [], "stub"

    monkeypatch.setattr(oris.MODEL, "loop", fake_loop)
    return seen


def _session(client):
    r = client.post("/api/oris/sessions", json={})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _chat(client, sid, context):
    r = client.post(
        f"/api/oris/sessions/{sid}/messages",
        data={"message": "hi", "context": context},
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_chat_uses_the_profile_key_the_ui_sends(open_studio, seen_profile):
    """frontend/src/store/useAntwanCore.ts posts {"profile": ...}."""
    sid = _session(open_studio)
    _chat(open_studio, sid, '{"profile": "media"}')
    assert seen_profile["profile"] == "media"


def test_chat_still_accepts_the_agent_profile_key(open_studio, seen_profile):
    sid = _session(open_studio)
    _chat(open_studio, sid, '{"agent_profile": "creator"}')
    assert seen_profile["profile"] == "creator"


def test_chat_without_a_profile_is_the_general_agent(open_studio, seen_profile):
    sid = _session(open_studio)
    _chat(open_studio, sid, "{}")
    assert seen_profile["profile"] == "general"


def test_an_unknown_profile_fails_closed_to_read_only(open_studio, seen_profile):
    """A typo must never hand the chat the general agent's mutating tools."""
    sid = _session(open_studio)
    _chat(open_studio, sid, '{"profile": "genral"}')
    assert seen_profile["profile"] == "media"
    assert not (oris.MUTATING_TOOLS & oris.AGENT_PROFILES["media"]["tools"])


def test_agent_profile_wins_over_the_alias(open_studio, seen_profile):
    sid = _session(open_studio)
    _chat(open_studio, sid, '{"agent_profile": "creator", "profile": "media"}')
    assert seen_profile["profile"] == "creator"


# -------------------------------------------- planner prompt model coverage


def test_planner_prompt_lists_every_catalog_model(monkeypatch):
    """The single-shot prompt must not hand-maintain a subset of the catalog."""
    seen = {}

    def fake_chat_json(messages, *, temperature=0.3):
        seen["system"] = messages[0]["content"]
        return {"reply": "ok", "steps": []}, "stub-model"

    monkeypatch.setattr(oris.MODEL, "chat_json", fake_chat_json)
    monkeypatch.setattr(type(oris.MODEL), "configured", property(lambda self: True))

    reply, label = oris.MODEL.plan("make a video", [], [], {})
    assert reply["reply"] == "ok" and label.startswith("llm:")

    system = seen["system"]
    missing = [m["model_type"] for m in DEFAULT_MODELS if m["model_type"] not in system]
    assert not missing, f"planner prompt never mentions {missing}"


def test_browser_hardening_headers_are_on_every_response():
    """nosniff / referrer / permissions on the SPA, the API and on errors.

    The middleware is registered after the access gate so it is outermost: the
    401 and 413 responses carry them too, which is where they matter most.
    """
    import os as _os
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        for path in ("/api/health", "/api/jobs"):
            r = client.get(path)
            assert r.headers.get("x-content-type-options") == "nosniff", path
            assert r.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
            assert "camera=()" in r.headers.get("permissions-policy", "")

        # An unauthenticated mutating call still gets them (401 from the gate).
        if _os.environ.get("WANGP_API_KEY"):
            r = client.post("/api/jobs", data={"mode": "text_to_video", "prompt": "x"})
            assert r.status_code == 401
            assert r.headers.get("x-content-type-options") == "nosniff"


def test_csp_is_measured_against_the_built_ui_not_guessed():
    """A strict CSP is only safe if the build actually satisfies it.

    The shell must have no inline <script> (script-src 'self' would block it)
    and the bundle must not need eval (no 'unsafe-eval'). Those are the two
    ways a dependency bump can invalidate the policy, so they are checked
    against the real dist whenever it has been built.
    """
    import re
    from pathlib import Path

    from app import config

    root = Path(__file__).resolve().parents[1]
    index = root / "frontend" / "dist" / "index.html"
    csp = config.DEFAULT_CSP
    assert "script-src 'self'" in csp
    assert "unsafe-eval" not in csp
    assert "unsafe-inline" not in csp.split("script-src")[1].split(";")[0]
    assert "style-src 'self' 'unsafe-inline'" in csp  # AntD styles at runtime
    assert "object-src 'none'" in csp and "base-uri 'self'" in csp

    if not index.is_file():
        import pytest

        pytest.skip("frontend/dist not built")
    html = index.read_text(encoding="utf-8")
    inline = [
        m
        for m in re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.S)
        if m.strip()
    ]
    assert inline == [], f"inline script would be blocked by the CSP: {inline[:1]}"
    for js in (root / "frontend" / "dist" / "assets").glob("*.js"):
        text = js.read_text(encoding="utf-8", errors="replace")
        assert "new Function(" not in text, f"{js.name} needs 'unsafe-eval'"
        assert "eval(" not in text, f"{js.name} needs 'unsafe-eval'"


def test_csp_header_is_sent_and_can_be_turned_off(monkeypatch):
    from fastapi.testclient import TestClient

    from app import config
    from app.main import app

    with TestClient(app) as client:
        r = client.get("/api/health")
        assert "script-src 'self'" in r.headers.get("content-security-policy", "")
        assert "frame-ancestors" not in r.headers["content-security-policy"]

        monkeypatch.setattr(config, "CSP", "")
        assert "content-security-policy" not in client.get("/api/health").headers

        monkeypatch.setattr(config, "CSP", "default-src 'none'")
        assert client.get("/api/health").headers["content-security-policy"] == (
            "default-src 'none'"
        )
