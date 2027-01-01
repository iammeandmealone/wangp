"""Startup housekeeping: stale zip temp files from abandoned downloads.

Run: python -m pytest tests/test_housekeeping.py -q
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")

from app import config  # noqa: E402
from app.main import _sweep_zip_tmp  # noqa: E402


def test_sweep_removes_only_old_zip_temp_files(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    zip_dir = tmp_path / "zip_tmp"
    zip_dir.mkdir()
    stale = zip_dir / "old.zip"
    fresh = zip_dir / "inflight.zip"
    keep_other = zip_dir / "notes.txt"
    for p in (stale, fresh, keep_other):
        p.write_bytes(b"x")
    hour_ago = time.time() - 3600
    os.utime(stale, (hour_ago, hour_ago))
    os.utime(keep_other, (hour_ago, hour_ago))

    assert _sweep_zip_tmp(max_age=600) == 1
    assert not stale.exists()
    assert fresh.exists()  # a download in progress is never touched
    assert keep_other.exists()  # only *.zip is ours to delete


def test_sweep_is_a_noop_without_the_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "missing")
    assert _sweep_zip_tmp() == 0
