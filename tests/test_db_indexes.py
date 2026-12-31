"""Schema indexes exist on a fresh/existing DB (connect() initializes each
DB file once per process; pre-index databases gain indexes on first connect).
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

from app import db, oris  # noqa: E402


def _index_names(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA index_list({table})").fetchall()}


def test_jobs_indexes():
    with db.connect() as conn:
        names = _index_names(conn, "jobs")
    assert {"idx_jobs_created", "idx_jobs_status_created", "idx_jobs_series"} <= names


def test_oris_indexes():
    with oris._conn() as conn:
        assert "idx_oris_messages_session" in _index_names(conn, "oris_messages")
        assert "idx_oris_sessions_updated" in _index_names(conn, "oris_sessions")


def test_connect_skips_schema_after_first_init(tmp_path, monkeypatch):
    """After the first connect for a DB file, later connects skip the
    schema/migration pass (sentinel SCHEMA is never executed)."""
    import app.config as cfg

    db_path = tmp_path / "jobs.db"
    monkeypatch.setattr(cfg, "DB_PATH", db_path)
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    job = db.create_job(prompt="warm")  # first connect: full init
    assert db.get_job(job["id"]) is not None

    monkeypatch.setattr(
        db, "SCHEMA", "CREATE TABLE IF NOT EXISTS connect_sentinel_tbl (a INTEGER)"
    )
    with db.connect() as conn:
        names = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "jobs" in names
        assert "connect_sentinel_tbl" not in names  # schema pass was skipped
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_connect_reinitializes_when_db_file_is_replaced(tmp_path, monkeypatch):
    """Deleting/replacing the DB file at the same path must re-init even
    though the path is in the initialized cache (jobs-table sentinel)."""
    import app.config as cfg

    db_path = tmp_path / "jobs.db"
    monkeypatch.setattr(cfg, "DB_PATH", db_path)
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    first = db.create_job(prompt="first")

    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            p.unlink()
    second = db.create_job(prompt="second")  # schema recreated from scratch
    assert db.get_job(second["id"])["prompt"] == "second"
    assert db.get_job(first["id"]) is None


def test_update_job_rejects_unknown_and_injected_fields(tmp_path, monkeypatch):
    import pytest

    import app.config as cfg

    monkeypatch.setattr(cfg, "DB_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    job = db.create_job(prompt="orig")
    db.update_job(job["id"], status="running", progress=42)
    assert db.get_job(job["id"])["status"] == "running"

    # keys reach the UPDATE text: anything outside the column whitelist is
    # rejected, including SQL-shaped keys and identity fields
    with pytest.raises(ValueError):
        db.update_job(job["id"], bogus_field=1)
    with pytest.raises(ValueError):
        db.update_job(job["id"], **{"status='x', prompt='hacked": "y"})
    with pytest.raises(ValueError):
        db.update_job(job["id"], id="other")

    after = db.get_job(job["id"])
    assert (
        after["status"] == "running"
        and after["prompt"] == "orig"
        and after["id"] == job["id"]
    )

    # virtual JSON fields still map through to their *_json columns
    db.update_job(job["id"], inputs=["a.mp4"], settings={"k": 1})
    after2 = db.get_job(job["id"])
    assert after2["inputs"] == ["a.mp4"] and after2["settings"] == {"k": 1}
