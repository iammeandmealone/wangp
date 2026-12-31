"""Database migration parity: databases created by older Antwan versions
(pre-series jobs schema, pre-schedule node_graphs schema) must open under
the current code — migrations add missing columns in place, legacy rows
stay readable, and new writes work.

The fixtures mimic the oldest anticipated on-disk shapes:
- jobs without series_id/series_title/shot_index/shot_count/instance_id
- node_graphs without schedule_cron/schedule_enabled/schedule_last_run_at
"""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import app.config as cfg  # noqa: E402
from app import db  # noqa: E402

LEGACY_SCHEMA = """
CREATE TABLE jobs (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    prompt TEXT NOT NULL DEFAULT '',
    negative_prompt TEXT NOT NULL DEFAULT '',
    model_type TEXT NOT NULL DEFAULT '',
    resolution TEXT NOT NULL DEFAULT '832x480',
    video_length INTEGER NOT NULL DEFAULT 81,
    num_inference_steps INTEGER NOT NULL DEFAULT 30,
    seed INTEGER NOT NULL DEFAULT -1,
    status TEXT NOT NULL DEFAULT 'queued',
    progress INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT '',
    inputs_json TEXT NOT NULL DEFAULT '[]',
    outputs_json TEXT NOT NULL DEFAULT '[]',
    settings_json TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE node_graphs (
    id TEXT PRIMARY KEY,
    instance_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    blocks_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE node_runs (
    id TEXT PRIMARY KEY,
    instance_id TEXT NOT NULL DEFAULT 'default',
    graph_id TEXT NOT NULL,
    status TEXT NOT NULL,
    steps_json TEXT NOT NULL DEFAULT '[]',
    output_json TEXT NOT NULL DEFAULT '{}',
    error_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _legacy_db(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(LEGACY_SCHEMA)
    conn.execute(
        "INSERT INTO jobs (id, mode, prompt, status, progress, outputs_json,"
        " created_at, updated_at)"
        " VALUES ('legacy1', 'text_to_video', 'old job', 'succeeded', 100,"
        " '[\"old.mp4\"]', '2024-01-01T00:00:00Z', '2024-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO node_graphs (id, instance_id, name, blocks_json,"
        " created_at, updated_at)"
        " VALUES ('g1', 'default', 'old flow', '[]',"
        " '2024-01-01T00:00:00Z', '2024-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    return path


def test_legacy_database_migrates_in_place(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "DB_PATH", _legacy_db(tmp_path))
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)

    # the legacy job row survives, with migrated column defaults filled in
    job = db.get_job("legacy1")
    assert job is not None and job["prompt"] == "old job"
    assert job["outputs"] == ["old.mp4"]
    assert job["instance_id"] == "default" and job["series_id"] == ""
    assert job["shot_index"] == 0 and job["settings"] == {}

    # listing / counting paths work on the migrated schema
    assert any(j["id"] == "legacy1" for j in db.list_jobs(10))
    assert db.status_counts().get("succeeded", 0) >= 1

    # new writes land in the migrated columns
    new = db.create_job(prompt="fresh job")
    db.update_job(new["id"], status="running", instance_id="studio-x", series_id="s1")
    again = db.get_job(new["id"])
    assert again["instance_id"] == "studio-x" and again["series_id"] == "s1"

    # legacy graph reads back; the scheduler's schedule-column query must
    # not fail on the old shape (this is the path that would break first)
    graph = db.get_graph("g1", "default")
    assert graph is not None and graph["name"] == "old flow"
    assert isinstance(db.list_scheduled_graphs(), list)

    saved = db.save_graph(
        "default", "new flow", [], schedule_cron="0 9 * * *", schedule_enabled=True
    )
    fetched = db.get_graph(saved["id"], "default")
    assert fetched["schedule_cron"] == "0 9 * * *"
    assert fetched["schedule_enabled"] in (1, True)
    assert any(g["id"] == saved["id"] for g in db.list_scheduled_graphs())


def test_migration_is_idempotent(tmp_path, monkeypatch):
    # opening an already-migrated DB again (fresh path registration is
    # per-process, so simulate by re-pointing at a copy) must not error or
    # duplicate columns
    import shutil

    src = _legacy_db(tmp_path)
    monkeypatch.setattr(cfg, "DB_PATH", src)
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    assert db.get_job("legacy1") is not None  # first open migrates

    copy_path = tmp_path / "copy.db"
    shutil.copy(src, copy_path)
    monkeypatch.setattr(cfg, "DB_PATH", copy_path)
    job = db.get_job("legacy1")
    assert job["instance_id"] == "default"
    cols = [r[1] for r in sqlite3.connect(copy_path).execute("PRAGMA table_info(jobs)")]
    assert len(cols) == len(set(cols))  # no duplicated columns from re-migration
