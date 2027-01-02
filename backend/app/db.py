"""SQLite job store (stdlib only, no ORM needed for a single-GPU queue)."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import config

_lock = threading.Lock()
_init_lock = threading.Lock()
_initialized_dbs: set[tuple[str, int]] = (
    set()
)  # (resolved path, inode) already schema-initialized in this process

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    prompt TEXT NOT NULL DEFAULT '',
    negative_prompt TEXT NOT NULL DEFAULT '',
    model_type TEXT NOT NULL DEFAULT '',
    resolution TEXT NOT NULL DEFAULT '832x480',
    video_length INTEGER NOT NULL DEFAULT 81,
    num_inference_steps INTEGER NOT NULL DEFAULT 30,
    seed INTEGER NOT NULL DEFAULT -1,
    status TEXT NOT NULL DEFAULT 'queued',   -- queued|running|succeeded|failed|cancelled
    progress INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT '',
    inputs_json TEXT NOT NULL DEFAULT '[]',
    outputs_json TEXT NOT NULL DEFAULT '[]',
    settings_json TEXT NOT NULL DEFAULT '{}',
    series_id TEXT NOT NULL DEFAULT '',
    series_title TEXT NOT NULL DEFAULT '',
    shot_index INTEGER NOT NULL DEFAULT 0,
    shot_count INTEGER NOT NULL DEFAULT 0,
    user_id INTEGER,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    is_public INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    is_disabled INTEGER NOT NULL DEFAULT 0,
    is_verified INTEGER NOT NULL DEFAULT 0,
    password_changed_at TEXT,
    created_at TEXT NOT NULL
);
"""

# Indexes live apart from SCHEMA: on a pre-series database the ALTER
# migration in _connect_and_migrate must add series_id/instance_id BEFORE
# any index referencing them is created — executescript(SCHEMA) would
# otherwise abort with "no such column" on the legacy table.
_JOBS_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_status_created ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_series ON jobs(series_id);
CREATE INDEX IF NOT EXISTS idx_jobs_instance_created ON jobs(instance_id, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_user_created ON jobs(user_id, created_at);
CREATE TABLE IF NOT EXISTS subscriptions (
    user_id INTEGER PRIMARY KEY, plan TEXT NOT NULL DEFAULT 'free',
    status TEXT NOT NULL DEFAULT 'free', period_end TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS password_resets (
    token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL, used_at TEXT
);
CREATE TABLE IF NOT EXISTS email_verifications (
    token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL, used_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
    actor_email TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _db_key(path: Path):
    try:
        return (str(path.resolve()), path.stat().st_ino)
    except OSError:
        return None


def _jobs_table_present(conn: sqlite3.Connection) -> bool:
    # Sentinel for the fast path: if the DB file was replaced by an empty
    # one at the same path, the jobs table is gone and we must re-init
    # even though the path/inode key may still be cached.
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'"
        ).fetchone()
        is not None
    )


def connect() -> sqlite3.Connection:
    config.ensure_dirs()
    db_path = Path(config.DB_PATH)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # Fast path: schema + migrations run once per DB file per process.
    # Worker pools poll claim_next_job() on every idle tick — re-running
    # executescript/migration checks on each connect just adds lock
    # contention in the SQLite WAL. Double-checked under _init_lock (NOT
    # _lock: callers often already hold it, and it is a plain Lock).
    key = _db_key(db_path)
    if key is not None and key in _initialized_dbs and _jobs_table_present(conn):
        return conn
    with _init_lock:
        if key is not None and key in _initialized_dbs and _jobs_table_present(conn):
            return conn
        _connect_and_migrate(conn)
        key = _db_key(db_path)
        if key is not None:
            _initialized_dbs.add(key)
    return conn


def _connect_and_migrate(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    # migrate pre-series databases
    cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
    for col, ddl in {
        "series_id": "TEXT NOT NULL DEFAULT ''",
        "series_title": "TEXT NOT NULL DEFAULT ''",
        "shot_index": "INTEGER NOT NULL DEFAULT 0",
        "shot_count": "INTEGER NOT NULL DEFAULT 0",
        "instance_id": "TEXT NOT NULL DEFAULT 'default'",
        "user_id": "INTEGER",
        "is_public": "INTEGER NOT NULL DEFAULT 0",
    }.items():
        if col not in cols:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {ddl}")
    conn.executescript(_JOBS_INDEXES)
    user_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    if "is_disabled" not in user_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN is_disabled INTEGER NOT NULL DEFAULT 0"
        )
    if "is_verified" not in user_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN is_verified INTEGER NOT NULL DEFAULT 0"
        )
    if "password_changed_at" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN password_changed_at TEXT")
    return conn


def _row_to_job(row: sqlite3.Row) -> dict:
    job = dict(row)
    for key in ("inputs_json", "outputs_json", "settings_json"):
        raw = job.pop(key)
        try:
            job[key[:-5]] = json.loads(raw)
        except Exception:
            job[key[:-5]] = [] if key.endswith("json") and "inputs" in key else {}
    return job


def create_job(**kw) -> dict:
    job_id = uuid.uuid4().hex
    now = _now()
    values = dict(
        id=job_id,
        mode="text_to_video",
        prompt="",
        negative_prompt="",
        model_type="",
        resolution="832x480",
        video_length=81,
        num_inference_steps=30,
        seed=-1,
        status="queued",
        progress=0,
        stage="Queued",
        inputs=[],
        outputs=[],
        settings={},
        series_id="",
        series_title="",
        shot_index=0,
        shot_count=0,
        user_id=None,
        is_public=0,
        error="",
        created_at=now,
        updated_at=now,
    )
    values.update(kw)
    if values.get("user_id") is None:
        # SaaS ownership: stamp the authenticated user when the caller
        # didn't pass one explicitly (chat-created jobs included).
        try:
            from .auth import current_user_id

            values["user_id"] = current_user_id.get()
        except Exception:
            pass
    values["inputs_json"] = json.dumps(values.pop("inputs"))
    values["outputs_json"] = json.dumps(values.pop("outputs"))
    values["settings_json"] = json.dumps(values.pop("settings"))
    cols = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    with _lock, connect() as conn:
        conn.execute(
            f"INSERT INTO jobs ({cols}) VALUES ({placeholders})", tuple(values.values())
        )
    return get_job(job_id)


def get_job(job_id: str) -> dict | None:
    with _lock, connect() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return _row_to_job(row) if row else None


def create_user(email: str, password_hash: str, is_admin: bool = False) -> dict:
    with _lock, connect() as conn:
        cur = conn.execute(
            "INSERT INTO users (email, password_hash, is_admin, created_at) "
            "VALUES (?, ?, ?, ?)",
            (email, password_hash, 1 if is_admin else 0, _now()),
        )
        user_id = cur.lastrowid
    return user_by_id(user_id)


def user_by_email(email: str) -> dict | None:
    with _lock, connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    return dict(row) if row else None


def user_by_id(user_id: int) -> dict | None:
    with _lock, connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def count_users() -> int:
    with _lock, connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def status_counts(instance_id: str | None = None) -> dict:
    with _lock, connect() as conn:
        if instance_id:
            rows = conn.execute(
                "SELECT status, COUNT(*) FROM jobs WHERE instance_id = ? GROUP BY status",
                (instance_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT status, COUNT(*) FROM jobs GROUP BY status"
            ).fetchall()
    return {r[0]: r[1] for r in rows}


def list_jobs(
    limit: int = 100, instance_id: str | None = None, user_id: int | None = None
) -> list[dict]:
    clauses: list[str] = []
    params: list = []
    if instance_id:
        clauses.append("instance_id = ?")
        params.append(instance_id)
    if user_id is not None:
        clauses.append("user_id = ?")
        params.append(user_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _lock, connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM jobs {where} ORDER BY created_at DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
    return [_row_to_job(r) for r in rows]


# Columns a caller may update (everything except identity/creation stamps),
# plus the virtual inputs/outputs/settings mapped to *_json columns below.
# Keys are interpolated into the UPDATE statement text, so anything outside
# this set is rejected instead of reaching SQL.
_JOB_UPDATE_FIELDS = {
    "mode",
    "prompt",
    "negative_prompt",
    "model_type",
    "resolution",
    "video_length",
    "num_inference_steps",
    "seed",
    "status",
    "progress",
    "stage",
    "inputs_json",
    "outputs_json",
    "settings_json",
    "series_id",
    "series_title",
    "shot_index",
    "shot_count",
    "error",
    "instance_id",
    "inputs",
    "outputs",
    "settings",
}


def update_job(job_id: str, **kw) -> None:
    if not kw:
        return
    unknown = sorted(set(kw) - _JOB_UPDATE_FIELDS)
    if unknown:
        raise ValueError(f"unknown job field(s): {', '.join(unknown)}")
    if "inputs" in kw:
        kw["inputs_json"] = json.dumps(kw.pop("inputs"))
    if "outputs" in kw:
        kw["outputs_json"] = json.dumps(kw.pop("outputs"))
    if "settings" in kw:
        kw["settings_json"] = json.dumps(kw.pop("settings"))
    kw["updated_at"] = _now()
    assignments = ", ".join(f"{k}=?" for k in kw)
    with _lock, connect() as conn:
        conn.execute(
            f"UPDATE jobs SET {assignments} WHERE id=?", (*kw.values(), job_id)
        )


def next_queued_job() -> dict | None:
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE status='queued' ORDER BY created_at ASC LIMIT 1"
        ).fetchone()
    return _row_to_job(row) if row else None


def claim_next_job() -> dict | None:
    """Atomically claim the oldest queued job (queued -> running) for a
    worker thread. Worker pools rely on this: the SELECT and the status
    flip happen under the same db lock/connection, so two threads can
    never claim (and double-run) the same row. The returned job dict is
    already marked running; queue_worker.run_job re-marks it as part of
    its own failure-handled section (idempotent)."""
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE status='queued' ORDER BY created_at ASC, rowid ASC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE jobs SET status='running', progress=1, stage='Starting', error='' "
            "WHERE id=? AND status='queued'",
            (row["id"],),
        )
        claimed = conn.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
    return _row_to_job(claimed) if claimed else None


def delete_job(job_id: str) -> bool:
    with _lock, connect() as conn:
        cur = conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
    return cur.rowcount > 0


def _safe_id(value) -> str:
    """Job ids are uuid hex; strip anything path-like (URL-sourced ids)."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(value)) or "_"


def job_dir(job_id: str) -> Path:
    return config.UPLOAD_DIR / _safe_id(job_id)


def job_output_dir(job_id: str) -> Path:
    return config.OUTPUT_DIR / _safe_id(job_id)


# --- Antwan Nodes: saved block graphs and their runs -------------------------

NODES_SCHEMA = """
CREATE TABLE IF NOT EXISTS node_graphs (
    id TEXT PRIMARY KEY,
    instance_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    blocks_json TEXT NOT NULL,
    schedule_cron TEXT NOT NULL DEFAULT '',
    schedule_enabled INTEGER NOT NULL DEFAULT 0,
    schedule_last_run_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_node_graphs_instance ON node_graphs(instance_id, updated_at);
CREATE TABLE IF NOT EXISTS node_runs (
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
CREATE INDEX IF NOT EXISTS idx_node_runs_graph ON node_runs(graph_id, created_at);
"""


def _ensure_nodes_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(NODES_SCHEMA)
    # migrate pre-schedule databases
    cols = {r[1] for r in conn.execute("PRAGMA table_info(node_graphs)")}
    for col, ddl in {
        "schedule_cron": "TEXT NOT NULL DEFAULT ''",
        "schedule_enabled": "INTEGER NOT NULL DEFAULT 0",
        "schedule_last_run_at": "TEXT NOT NULL DEFAULT ''",
    }.items():
        if col not in cols:
            conn.execute(f"ALTER TABLE node_graphs ADD COLUMN {col} {ddl}")


def _json(v) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def save_graph(
    instance_id: str,
    name: str,
    blocks: list[dict],
    graph_id: str | None = None,
    schedule_cron: str | None = None,
    schedule_enabled: bool | None = None,
) -> dict:
    now = _now()
    with _lock, connect() as conn:
        _ensure_nodes_schema(conn)
        if graph_id:
            sets: dict = {"name": name, "blocks_json": _json(blocks), "updated_at": now}
            if schedule_cron is not None:
                sets["schedule_cron"] = schedule_cron
            if schedule_enabled is not None:
                sets["schedule_enabled"] = 1 if schedule_enabled else 0
            assignments = ", ".join(f"{k}=?" for k in sets)
            cur = conn.execute(
                f"UPDATE node_graphs SET {assignments} WHERE id=? AND instance_id=?",
                (*sets.values(), graph_id, instance_id),
            )
            if cur.rowcount == 0:
                graph_id = None
        if not graph_id:
            graph_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO node_graphs (id, instance_id, name, blocks_json, schedule_cron,"
                " schedule_enabled, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    graph_id,
                    instance_id,
                    name,
                    _json(blocks),
                    schedule_cron or "",
                    1 if schedule_enabled else 0,
                    now,
                    now,
                ),
            )
    return get_graph(graph_id, instance_id)


def get_graph(graph_id: str, instance_id: str) -> dict | None:
    with _lock, connect() as conn:
        _ensure_nodes_schema(conn)
        row = conn.execute(
            "SELECT * FROM node_graphs WHERE id=? AND instance_id=?",
            (graph_id, instance_id),
        ).fetchone()
    return _graph_row(row) if row else None


def list_graphs(instance_id: str) -> list[dict]:
    with _lock, connect() as conn:
        _ensure_nodes_schema(conn)
        rows = conn.execute(
            "SELECT * FROM node_graphs WHERE instance_id=? ORDER BY updated_at DESC",
            (instance_id,),
        ).fetchall()
    return [_graph_row(r) for r in rows]


def delete_graph(graph_id: str, instance_id: str) -> bool:
    with _lock, connect() as conn:
        _ensure_nodes_schema(conn)
        cur = conn.execute(
            "DELETE FROM node_graphs WHERE id=? AND instance_id=?",
            (graph_id, instance_id),
        )
    return cur.rowcount > 0


def _graph_row(row) -> dict:
    d = dict(row)
    d["blocks"] = json.loads(d.pop("blocks_json") or "[]")
    d["schedule_enabled"] = bool(d.get("schedule_enabled"))
    return d


def list_scheduled_graphs() -> list[dict]:
    """All enabled graphs with a cron expression (every instance — the
    scheduler fires across instances, each run stays instance-scoped)."""
    with _lock, connect() as conn:
        _ensure_nodes_schema(conn)
        rows = conn.execute(
            "SELECT * FROM node_graphs WHERE schedule_enabled=1 AND schedule_cron<>''"
            " ORDER BY updated_at"
        ).fetchall()
    return [_graph_row(r) for r in rows]


def mark_schedule_fired(graph_id: str, when_iso: str) -> None:
    """Record a schedule slot as consumed (fired or skipped), so the next
    slot is computed from it and missed slots never burst-fire."""
    with _lock, connect() as conn:
        _ensure_nodes_schema(conn)
        conn.execute(
            "UPDATE node_graphs SET schedule_last_run_at=? WHERE id=?",
            (when_iso, graph_id),
        )


def graph_has_running_run(graph_id: str) -> bool:
    with _lock, connect() as conn:
        _ensure_nodes_schema(conn)
        row = conn.execute(
            "SELECT 1 FROM node_runs WHERE graph_id=? AND status='running' LIMIT 1",
            (graph_id,),
        ).fetchone()
    return row is not None


def create_run(instance_id: str, graph_id: str) -> dict:
    run_id, now = uuid.uuid4().hex, _now()
    with _lock, connect() as conn:
        _ensure_nodes_schema(conn)
        conn.execute(
            "INSERT INTO node_runs (id, instance_id, graph_id, status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?)",
            (run_id, instance_id, graph_id, "running", now, now),
        )
    return get_run(run_id, instance_id)


def update_run(
    run_id: str,
    status: str | None = None,
    steps: list | None = None,
    output: dict | None = None,
    error: dict | None = None,
) -> None:
    fields: dict = {"updated_at": _now()}
    if status is not None:
        fields["status"] = status
    if steps is not None:
        fields["steps_json"] = _json(steps)
    if output is not None:
        fields["output_json"] = _json(output)
    if error is not None:
        fields["error_json"] = _json(error)
    assignments = ", ".join(f"{k}=?" for k in fields)
    with _lock, connect() as conn:
        _ensure_nodes_schema(conn)
        conn.execute(
            f"UPDATE node_runs SET {assignments} WHERE id=?", (*fields.values(), run_id)
        )


def get_run(run_id: str, instance_id: str | None = None) -> dict | None:
    """Fetch a run. instance_id=None skips the scope check (media playback only)."""
    with _lock, connect() as conn:
        _ensure_nodes_schema(conn)
        if instance_id is None:
            row = conn.execute(
                "SELECT * FROM node_runs WHERE id=?", (run_id,)
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM node_runs WHERE id=? AND instance_id=?",
                (run_id, instance_id),
            ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["steps"] = json.loads(d.pop("steps_json") or "[]")
    d["output"] = json.loads(d.pop("output_json") or "{}")
    d["error"] = json.loads(d.pop("error_json") or "{}")
    return d


def fail_interrupted_runs() -> int:
    """A run lives in a background thread. After a restart, any run still marked
    running was interrupted: mark it failed so the Flow screen does not spin forever."""
    with _lock, connect() as conn:
        _ensure_nodes_schema(conn)
        cur = conn.execute(
            "UPDATE node_runs SET status='failed', error_json=?, updated_at=? WHERE status='running'",
            (
                _json(
                    {
                        "message": "The studio restarted while this flow was running. Run it again.",
                        "block": None,
                    }
                ),
                _now(),
            ),
        )
    return cur.rowcount


def get_subscription(user_id: int) -> dict | None:
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT * FROM subscriptions WHERE user_id = ?", (user_id,)
        ).fetchone()
    return dict(row) if row else None


def upsert_subscription(
    user_id: int, plan: str, status: str, period_end: str | None
) -> dict | None:
    now = _now()
    with _lock, connect() as conn:
        conn.execute(
            "INSERT INTO subscriptions"
            " (user_id, plan, status, period_end, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET"
            " plan = excluded.plan, status = excluded.status,"
            " period_end = excluded.period_end, updated_at = excluded.updated_at",
            (user_id, plan, status, period_end, now, now),
        )
        conn.commit()
    return get_subscription(user_id)


def count_jobs_since(user_id: int, since_iso: str) -> int:
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM jobs" " WHERE user_id = ? AND created_at >= ?",
            (user_id, since_iso),
        ).fetchone()
    return int(row["n"]) if row else 0


def count_active_jobs(user_id: int) -> int:
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM jobs"
            " WHERE user_id = ? AND status IN ('queued', 'running')",
            (user_id,),
        ).fetchone()
    return int(row["n"]) if row else 0


def list_users() -> list[dict]:
    with _lock, connect() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def set_user_disabled(user_id: int, disabled: bool) -> None:
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE users SET is_disabled = ? WHERE id = ?",
            (1 if disabled else 0, user_id),
        )
        conn.commit()


def set_password_hash(user_id: int, password_hash: str) -> None:
    # Stamping password_changed_at lets the auth middleware revoke every
    # token issued before this change (see auth.parse_token v2 iat).
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ?, password_changed_at = ?"
            " WHERE id = ?",
            (password_hash, _now(), user_id),
        )
        conn.commit()


def store_password_reset(user_id: int, token_hash: str, expires_at: str) -> None:
    with _lock, connect() as conn:
        conn.execute(
            "INSERT INTO password_resets (token_hash, user_id, expires_at, used_at)"
            " VALUES (?, ?, ?, NULL)"
            " ON CONFLICT(token_hash) DO UPDATE SET user_id = excluded.user_id,"
            " expires_at = excluded.expires_at, used_at = NULL",
            (token_hash, user_id, expires_at),
        )
        conn.commit()


def consume_password_reset(token_hash: str) -> int | None:
    """Return the user_id for a live reset token and burn it (single-use)."""
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT user_id, expires_at, used_at FROM password_resets"
            " WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()
        if not row or row["used_at"] or row["expires_at"] <= _now():
            return None
        conn.execute(
            "UPDATE password_resets SET used_at = ? WHERE token_hash = ?",
            (_now(), token_hash),
        )
        conn.commit()
    return int(row["user_id"])


def count_jobs_by_day(user_id: int, since_iso: str) -> dict[str, int]:
    with _lock, connect() as conn:
        rows = conn.execute(
            "SELECT substr(created_at, 1, 10) AS day, COUNT(*) AS n FROM jobs"
            " WHERE user_id = ? AND created_at >= ? GROUP BY day",
            (user_id, since_iso),
        ).fetchall()
    return {r["day"]: int(r["n"]) for r in rows}


def set_user_verified(user_id: int) -> None:
    with _lock, connect() as conn:
        conn.execute("UPDATE users SET is_verified = 1 WHERE id = ?", (user_id,))
        conn.commit()


def store_verification_token(user_id: int, token_hash: str, expires_at: str) -> None:
    with _lock, connect() as conn:
        conn.execute(
            "INSERT INTO email_verifications"
            " (token_hash, user_id, expires_at, used_at)"
            " VALUES (?, ?, ?, NULL)"
            " ON CONFLICT(token_hash) DO UPDATE SET user_id = excluded.user_id,"
            " expires_at = excluded.expires_at, used_at = NULL",
            (token_hash, user_id, expires_at),
        )
        conn.commit()


def consume_verification_token(token_hash: str) -> int | None:
    """Return the user_id for a live verification token and burn it."""
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT user_id, expires_at, used_at FROM email_verifications"
            " WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()
        if not row or row["used_at"] or row["expires_at"] <= _now():
            return None
        conn.execute(
            "UPDATE email_verifications SET used_at = ? WHERE token_hash = ?",
            (_now(), token_hash),
        )
        conn.commit()
    return int(row["user_id"])


def set_user_email(user_id: int, email: str) -> None:
    """Change email and reset verification: the new address must prove
    ownership via the verification flow before it counts as verified."""
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE users SET email = ?, is_verified = 0 WHERE id = ?",
            (email, user_id),
        )
        conn.commit()


def record_audit(
    user_id: int | None,
    actor_email: str,
    action: str,
    target: str = "",
    detail: str = "",
) -> None:
    with _lock, connect() as conn:
        conn.execute(
            "INSERT INTO audit_log"
            " (user_id, actor_email, action, target, detail, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, actor_email, action, target, detail, _now()),
        )
        conn.commit()


def list_audit(limit: int = 100) -> list[dict]:
    """Newest-first security/account events for the admin surface."""
    with _lock, connect() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def set_job_public(job_id: str, public: bool) -> None:
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE jobs SET is_public = ? WHERE id = ?",
            (1 if public else 0, job_id),
        )
        conn.commit()


def get_public_job(job_id: str) -> dict | None:
    """A shared, finished job for the public showcase (else None)."""
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE id = ? AND is_public = 1"
            " AND status = 'succeeded'",
            (job_id,),
        ).fetchone()
    return _row_to_job(row) if row else None


def get_public_jobs(limit: int = 24, model_type: str | None = None) -> list[dict]:
    with _lock, connect() as conn:
        if model_type:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE is_public = 1 AND status = 'succeeded'"
                " AND model_type = ? ORDER BY created_at DESC LIMIT ?",
                (model_type, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE is_public = 1 AND status = 'succeeded'"
                " ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [_row_to_job(r) for r in rows]
