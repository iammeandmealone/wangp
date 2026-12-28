"""Schema indexes exist on a fresh/existing DB (connect() runs them every time,
so pre-index databases gain them without a migration step)."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault("DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test"))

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
