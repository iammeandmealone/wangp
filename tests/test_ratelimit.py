"""The endpoints that cost real money have a budget.

Chat messages can be several LLM round-trips plus GPU jobs, and every queued job
holds the GPU for minutes. Neither route had any limit, so one client — or a
stuck UI retry loop — could drain an LLM budget or fill the queue for everyone
else with nothing but a valid key.

The limiter is an in-process sliding window, matching the documented
single-process deployment (no Redis to operate).
"""

import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

from app import config, ratelimit  # noqa: E402


def test_the_allowance_is_spent_then_refused():
    key = "unit-a"
    for i in range(3):
        assert ratelimit.check(key, 3) == 0.0, i
    wait = ratelimit.check(key, 3)
    assert 0 < wait <= 60, wait
    assert ratelimit.hits(key) == 3  # the refused hit is not counted


def test_a_refused_hit_is_not_pushed_further_out():
    """Hammering must not extend the wait: the answer stays honest."""
    key = "unit-b"
    ratelimit.check(key, 1)
    first = ratelimit.check(key, 1)
    for _ in range(20):
        assert abs(ratelimit.check(key, 1) - first) < 0.05


def test_the_window_slides(monkeypatch):
    key = "unit-c"
    clock = {"now": 1000.0}
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: clock["now"])
    assert ratelimit.check(key, 2) == 0.0
    assert ratelimit.check(key, 2) == 0.0
    assert ratelimit.check(key, 2) > 0
    clock["now"] += 59.0  # still inside the minute
    assert ratelimit.check(key, 2) > 0
    clock["now"] += 1.5  # both old hits have aged out
    assert ratelimit.check(key, 2) == 0.0


def test_zero_means_unlimited_and_keys_are_independent():
    assert all(ratelimit.check("unit-d", 0) == 0.0 for _ in range(100))
    for _ in range(2):
        assert ratelimit.check("studio-alpha:job", 2) == 0.0
    assert ratelimit.check("studio-alpha:job", 2) > 0
    assert ratelimit.check("studio-beta:job", 2) == 0.0  # other studio, own budget


# --- the routes ------------------------------------------------------------ #


def _client():
    from fastapi.testclient import TestClient

    from app.main import app

    return TestClient(app)


def test_job_creation_is_limited_per_instance(monkeypatch):
    monkeypatch.setattr(config, "JOB_RATE_LIMIT", 2)
    marker = "ratelimit-" + uuid.uuid4().hex[:8]
    with _client() as client:
        headers = {"X-Instance-Id": "limited-studio"}
        data = {"mode": "text_to_video", "prompt": marker}
        codes = [client.post("/api/jobs", data=data, headers=headers).status_code for _ in range(2)]
        assert codes == [201, 201], codes
        refused = client.post("/api/jobs", data=data, headers=headers)
        assert refused.status_code == 429, refused.text
        assert int(refused.headers["Retry-After"]) >= 1
        assert "try again in" in refused.json()["detail"]
        # same key, different studio: its own allowance
        other = client.post("/api/jobs", data=data, headers={"X-Instance-Id": "other-studio"})
        other_ok = other.status_code == 201
        assert other_ok, other.text
        # and the dry-run validate endpoint is not budgeted (it renders nothing)
        dry = client.post("/api/wangp/validate", data=data, headers=headers)
        assert dry.status_code != 429, dry.text  # dry-run renders nothing: unbudgeted


def test_chat_messages_are_limited(monkeypatch):
    monkeypatch.setattr(config, "CHAT_RATE_LIMIT", 1)
    sid = "ratelimit-" + uuid.uuid4().hex[:8]
    with _client() as client:
        created = client.post("/api/oris/sessions", json={})
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        first = client.post(
            f"/api/oris/sessions/{sid}/messages", data={"message": "hi", "context": "{}"}
        )
        assert first.status_code == 200, first.text
        second = client.post(
            f"/api/oris/sessions/{sid}/messages", data={"message": "hi again", "context": "{}"}
        )
        assert second.status_code == 429, second.text
        # the streaming twin shares the same budget
        stream = client.post(
            f"/api/oris/sessions/{sid}/messages/stream",
            data={"message": "and again", "context": "{}"},
        )
        assert stream.status_code == 429, stream.text


def test_the_defaults_are_generous_enough_for_a_human(monkeypatch):
    """A person cannot type 30 prompts a minute; a script can."""
    assert 10 <= config.CHAT_RATE_LIMIT <= 120
    assert 10 <= config.JOB_RATE_LIMIT <= 120
    # and both are documented where the other limits are
    env = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    assert "WANGP_CHAT_RATE_LIMIT" in env and "WANGP_JOB_RATE_LIMIT" in env
