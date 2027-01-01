"""A full disk must be a clean 507, not a half-written render.

Everything a job needs lands under DATA_DIR. When the volume fills, the failure
used to be a renderer dying mid-encode — or a truncated mp4 served as if it were
finished. The check happens before work starts, and /api/health reports the
space so a monitor can alert first.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

from app import config, diskguard  # noqa: E402


def _usage(free):
    return type("U", (), {"total": 10**12, "used": 10**12 - free, "free": free})()


def test_shortfall_is_zero_when_there_is_room(monkeypatch, tmp_path):
    monkeypatch.setattr(diskguard.shutil, "disk_usage", lambda p: _usage(10**11))
    assert diskguard.shortfall(tmp_path, 1024 * 1024) == 0


def test_shortfall_reports_what_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(diskguard.shutil, "disk_usage", lambda p: _usage(100 * 1024 * 1024))
    missing = diskguard.shortfall(tmp_path, 1024 * 1024 * 1024)
    assert missing == 924 * 1024 * 1024
    assert diskguard.free_bytes(tmp_path) == 100 * 1024 * 1024


def test_the_check_can_be_disabled(monkeypatch, tmp_path):
    monkeypatch.setattr(diskguard.shutil, "disk_usage", lambda p: _usage(0))
    assert diskguard.shortfall(tmp_path, 0) == 0


def test_a_missing_directory_measures_the_nearest_existing_parent(monkeypatch, tmp_path):
    seen = []

    def usage(p):
        seen.append(p)
        if Path(p) != Path(tmp_path):
            raise FileNotFoundError(p)
        return _usage(2048 * 1024 * 1024)

    monkeypatch.setattr(diskguard.shutil, "disk_usage", usage)
    assert diskguard.free_bytes(tmp_path / "not" / "created" / "yet") == 2048 * 1024 * 1024
    assert len(seen) > 1  # it walked up


def test_job_creation_is_refused_with_507_when_the_disk_is_short(monkeypatch):
    """Nothing is written, nothing is queued — and the message says what to do."""
    import uuid

    from fastapi.testclient import TestClient

    from app.main import app, _require_disk_space

    monkeypatch.setattr(diskguard.shutil, "disk_usage", lambda p: _usage(1024 * 1024))
    monkeypatch.setattr(config, "MIN_FREE_DISK_MB", 512)
    marker = "disk-" + uuid.uuid4().hex[:8]
    with TestClient(app) as client:
        r = client.post("/api/jobs", data={"mode": "text_to_video", "prompt": marker})
        assert r.status_code == 507, r.text
        assert "not enough space" in r.json()["detail"]
        assert "Delete old jobs" in r.json()["detail"]
        listed = client.get("/api/jobs").json()
        rows = listed["jobs"] if isinstance(listed, dict) else listed
        assert all(j["prompt"] != marker for j in rows)
        assert client.get("/api/health").json()["disk"]["low"] is True
        # the same guard is importable and says nothing when there is room
        monkeypatch.setattr(diskguard.shutil, "disk_usage", lambda p: _usage(10**11))
        assert _require_disk_space("this job") is None


def test_health_reports_free_space_even_when_plenty(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        disk = client.get("/api/health").json()["disk"]
        assert disk["free_mb"] > 0 and disk["min_free_mb"] >= 0
        assert disk["low"] is False
