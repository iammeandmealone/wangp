"""Oris — the model inside Antwan (our own agent for the Antwan app).

Antwan is the app (this website); Oris is its model: an independent agent
implementation in this repo (MIT),
that works on WanGP's models through an everyday loop:
select a template per generation tool -> supply/select source
media -> describe the result -> review the media and refine in the same
conversation:

    message (+ optional attachments / media references like
             "the previous video" or "the frame at 2 seconds")
      -> plan steps with whitelisted tools   (LLM if configured, else local rules)
      -> preflight (inputs/model/template checks) before queueing
      -> execute tools (queue a WanGP job / inspect media / regenerate a take)
      -> report what happened, with the full tool trace, in a saved session

Core mechanisms: per-tool named templates with defaults, explicit
model/template requests win, a configured default template remembered per
chat, media references resolved to recent results, and
inspect-then-regenerate refinement. Deliberately out of scope: code
execution, web search, scheduler, plugins/MCP.

Former agent names kept working as aliases: Antwan (app.antwan, /api/antwan/*)
— the agent was briefly called Antwan before the Oris=model / Antwan=app
split — plus Studio Agent (app.agent).

Safety: the LLM (if any) can only choose from TOOLS below and fill their
parameters. It can never run shell/Python, read arbitrary files, or call
anything else. Generation always goes through the normal serial job queue.
"""

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import config, db, llm, oscript
from .models_catalog import (
    NAMED_TEMPLATES,
    detect_model_alias,
    find_model,
    find_template,
    models_for_mode,
    template_by_alias,
    template_for,
)
from .pipeline import build_settings

# --------------------------------------------------------------------------
# Session store (saved chat sessions)
# --------------------------------------------------------------------------
AGENT_NAME = "Oris"
# The everyday loop Oris follows (see module docstring).
WORKFLOW = [
    "discover a model/template",
    "validate (preflight)",
    "generate",
    "inspect the result",
    "regenerate / refine in this chat",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS oris_sessions (
    id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oris_messages (
    id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
    role TEXT NOT NULL,           -- user | assistant
    content TEXT NOT NULL DEFAULT '',
    steps_json TEXT NOT NULL DEFAULT '[]',
    attachments_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oris_preferences (
    session_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (session_id, key)
);
CREATE INDEX IF NOT EXISTS idx_oris_messages_session ON oris_messages(session_id, created_at);
CREATE TABLE IF NOT EXISTS oris_memory (
    id TEXT PRIMARY KEY, text TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'note',
    session_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oris_sessions_updated ON oris_sessions(updated_at);
CREATE INDEX IF NOT EXISTS idx_oris_memory_updated ON oris_memory(updated_at);
"""

TOOL_NAMES = {
    "plan_shots",
    "build_settings",
    "generate_video",
    "generate_series",
    "check_job",
    "wait_for_job",
    "chain_jobs",
    "list_jobs",
    "list_models",
    "model_info",
    "validate_settings",
    "inspect_media",
    "regenerate_job",
    "list_templates",
    "list_presets",
    "set_default_template",
    "clear_default_template",
    "cancel_job",
    "delete_job",
    "remember_memory",
    "recall_memory",
    "forget_memory",
}
# The queue worker's terminal states (db.py documents them). Kept in ONE place so
# no tool ever waits for / chains from a status the worker never writes.
TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")
MODES = {"text_to_video", "image_to_video", "video_recreate"}  # video-only

TOOL_DEFS = [
    {
        "name": "plan_shots",
        "description": "Break a request into a shot list (no generation).",
        "params": ["topic", "shot_count"],
    },
    {
        "name": "build_settings",
        "description": "Preview the official WanGP settings dict for a request (no generation).",
        "params": [
            "mode",
            "model_type",
            "template",
            "prompt",
            "negative_prompt",
            "resolution",
            "video_length",
            "num_inference_steps",
            "seed",
            "settings",
        ],
    },
    {
        "name": "generate_video",
        "description": "Queue a video job (text/image-to-video or video recreate) through the WanGP pipeline.",
        "params": [
            "mode",
            "model_type",
            "template",
            "prompt",
            "negative_prompt",
            "resolution",
            "video_length",
            "num_inference_steps",
            "seed",
            "settings",
        ],
    },
    {
        "name": "generate_series",
        "description": "Plan a multi-shot series and queue one job per shot (same pipeline queue, in order).",
        "params": [
            "topic",
            "shot_count",
            "mode",
            "model_type",
            "style_prompt",
            "resolution",
            "video_length",
            "num_inference_steps",
            "seed",
        ],
    },
    {
        "name": "check_job",
        "description": "Report status/outputs of a job (job_id or 'latest').",
        "params": ["job_id"],
    },
    {
        "name": "list_jobs",
        "description": "List recent jobs and their statuses.",
        "params": ["limit", "status"],
    },
    {
        "name": "list_models",
        "description": "Discover WanGP models (curated catalog; live metadata in api mode) optionally filtered by mode/query.",
        "params": ["mode", "query"],
    },
    {
        "name": "model_info",
        "description": "Inspect one model_type: catalog role, and in api mode its live schema/defaults/availability from WanGP.",
        "params": ["model_type"],
    },
    {
        "name": "validate_settings",
        "description": "Preflight-check mode/model/prompt/attachments and preview effective WanGP settings (no generation).",
        "params": ["mode", "model_type", "template", "prompt"],
    },
    {
        "name": "inspect_media",
        "description": "Inspect a job's output media: dimensions, fps, duration, size.",
        "params": ["job_id"],
    },
    {
        "name": "regenerate_job",
        "description": "Create a new take of a job with a new seed, keeping its prompt/model/inputs.",
        "params": ["job_id", "seed"],
    },
    {
        "name": "cancel_job",
        "description": "Cancel a queued or running job (job_id or 'latest'). Only when the user asks to cancel/stop it.",
        "params": ["job_id"],
    },
    {
        "name": "delete_job",
        "description": "Delete a job and its files (job_id or 'latest'). Running jobs must be cancelled first. Only when the user explicitly asks to delete/remove it.",
        "params": ["job_id"],
    },
    {
        "name": "list_templates",
        "description": "List Oris's named per-tool templates (model + defaults) and this chat's default template.",
        "params": [],
    },
    {
        "name": "list_presets",
        "description": "List Antwan Studio's custom video model presets (optional mode filter).",
        "params": ["mode"],
    },
    {
        "name": "wait_for_job",
        "description": "Poll a job until it finishes (completed/failed/cancelled) or timeout_s (default 30, max 60) so you can chain the next step.",
        "params": ["job_id", "timeout_s"],
    },
    {
        "name": "chain_jobs",
        "description": "Queue a video_recreate job using the output video of a completed source job (job_id or 'latest').",
        "params": [
            "source_job_id",
            "prompt",
            "mode",
            "model_type",
            "resolution",
            "steps",
        ],
    },
    {
        "name": "set_default_template",
        "description": "Remember a template as this chat's default ; explicit requests still win.",
        "params": ["template"],
    },
    {
        "name": "clear_default_template",
        "description": "Forget this chat's default template.",
        "params": [],
    },
    {
        "name": "remember_memory",
        "description": "Save a fact/preference to studio-wide memory (all chats, unlike the per-chat default template). Use when the user asks Oris to remember something.",
        "params": ["text", "kind"],
    },
    {
        "name": "recall_memory",
        "description": "Recall remembered facts/preferences (studio-wide), optionally filtered by a query substring. Lists ids usable with forget_memory.",
        "params": ["query", "limit"],
    },
    {
        "name": "forget_memory",
        "description": "Delete a remembered fact by memory_id (from recall_memory) or matching text. Only when the user asks to forget something.",
        "params": ["memory_id", "text"],
    },
]

# Tool permissions + agent profiles (OpenCode-style composition): an agent is
# a named bundle of a system-prompt addendum and a tool allow-list drawn from
# the one registry above. Read-only bundles can never reach mutating tools.
MUTATING_TOOLS = {
    "generate_video",
    "generate_series",
    "regenerate_job",
    "set_default_template",
    "clear_default_template",
    "cancel_job",
    "delete_job",
    "remember_memory",
    "forget_memory",
}
READONLY_TOOLS = TOOL_NAMES - MUTATING_TOOLS

AGENT_PROFILES = {
    "general": {
        "description": "Primary agent: every tool (default).",
        "tools": set(TOOL_NAMES),
        "prompt": "",
    },
    "media": {
        "description": "Read-only librarian subagent: inspect/list/plan/preview only.",
        "tools": set(READONLY_TOOLS),
        "prompt": "You are in read-only media mode: inspect, list, plan and preview only - never queue generation. "
        "If the user wants something generated, finish by saying so and what to ask instead.\n",
    },
    "creator": {
        "description": "Generation-focused subagent: create jobs, validate first.",
        "tools": {
            "plan_shots",
            "build_settings",
            "validate_settings",
            "generate_video",
            "generate_series",
            "list_models",
            "model_info",
            "list_templates",
            "list_presets",
            "wait_for_job",
            "cancel_job",
            "delete_job",
            "remember_memory",
            "recall_memory",
            "forget_memory",
        },
        "prompt": "You are in creator mode: focus on generating. Validate with validate_settings when unsure, "
        "then queue, and report the job id from the result.\n",
    },
}


def tool_schema_text(profile: str = "general") -> str:
    """Prompt-facing tool list generated from TOOL_DEFS + the profile's
    allow-list, so planner prompts can never drift from the real registry."""
    allowed = AGENT_PROFILES.get(profile, AGENT_PROFILES["general"])["tools"]
    lines = []
    for d in TOOL_DEFS:
        if d["name"] in allowed:
            params = ", ".join(d["params"]) or "no params"
            lines.append(f"- {d['name']}({params}): {d['description']}")
    return "\n".join(lines)


# Default templates: model + steps per mode.
TEMPLATES = {
    "text_to_video": {"model_type": "ltx2_25_22B_distilled", "num_inference_steps": 8},
    "image_to_video": {"model_type": "i2v_2_2", "num_inference_steps": 30},
    "video_recreate": {"model_type": "bernini", "num_inference_steps": 30},
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


_ORIS_SCHEMA_OBJECTS = {
    "oris_sessions",
    "oris_messages",
    "oris_preferences",
    "oris_memory",
    "idx_oris_messages_session",
    "idx_oris_sessions_updated",
    "idx_oris_memory_updated",
}
_ORIS_LEGACY_TABLES = {
    "antwan_sessions",
    "antwan_messages",
    "antwan_preferences",
}


def _conn():
    conn = db.connect()
    existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    # Fast path: current tables+indexes all present and no legacy tables
    # left to migrate — the executescript below is then a pure no-op, so
    # skip it (this runs on every Oris DB op).
    if _ORIS_SCHEMA_OBJECTS <= existing and not (_ORIS_LEGACY_TABLES & existing):
        return conn
    # One-time migration from the former name (the brief antwan_* era
    # -> canonical oris_*): saved chats and remembered default templates
    # must survive the rename.
    for old_name, new_name in (
        ("antwan_sessions", "oris_sessions"),
        ("antwan_messages", "oris_messages"),
        ("antwan_preferences", "oris_preferences"),
    ):
        if old_name in existing and new_name not in existing:
            conn.execute(f"ALTER TABLE {old_name} RENAME TO {new_name}")
            existing.discard(old_name)
            existing.add(new_name)
    # If both preference tables exist (one created empty by SCHEMA under a
    # former name), merge the rows over instead of losing them.
    if "antwan_preferences" in existing and "oris_preferences" in existing:
        conn.execute(
            "INSERT OR IGNORE INTO oris_preferences "
            "SELECT session_id, key, value FROM antwan_preferences"
        )
        conn.execute("DROP TABLE antwan_preferences")
        existing.discard("antwan_preferences")
    conn.executescript(SCHEMA)
    return conn


def _loads_list(raw) -> list:
    """Decode a stored JSON column that should hold a list. Corrupt or
    legacy-shaped values (invalid JSON, a bare string/number/object)
    degrade to [] instead of crashing get_session for that chat forever."""
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def _safe_session_id(session_id: str) -> str:
    """Session ids are uuid hex; strip anything path-like. Defense in depth
    for URL-sourced ids reaching filesystem paths (every caller benefits)."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(session_id)) or "_"


def oris_upload_dir(session_id: str) -> Path:
    p = config.DATA_DIR / "oris_uploads" / _safe_session_id(session_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


# former names kept for compat (app.antwan/app.agent shims)
antwan_upload_dir = oris_upload_dir
agent_upload_dir = oris_upload_dir


def _get_preference(session_id: str, key: str) -> str | None:
    with db._lock, _conn() as conn:
        row = conn.execute(
            "SELECT value FROM oris_preferences WHERE session_id=? AND key=?",
            (session_id, key),
        ).fetchone()
    return row["value"] if row and row["value"] else None


def _set_preference(session_id: str, key: str, value: str) -> None:
    with db._lock, _conn() as conn:
        conn.execute(
            "INSERT INTO oris_preferences (session_id,key,value) VALUES (?,?,?) "
            "ON CONFLICT(session_id,key) DO UPDATE SET value=excluded.value",
            (session_id, key, value),
        )


def _clear_preference(session_id: str, key: str) -> None:
    with db._lock, _conn() as conn:
        conn.execute(
            "DELETE FROM oris_preferences WHERE session_id=? AND key=?",
            (session_id, key),
        )


def _default_template(session_id: str) -> str | None:
    """This chat's configured default template (per-tool template)."""
    return _get_preference(session_id, "default_template")


# Studio-wide memory: facts/preferences remembered across ALL chats (unlike
# the per-chat default template above). Stored in oris_memory; injected into
# both planners' prompts so any session can use what earlier chats taught.
MEMORY_KINDS = {"preference", "fact", "note"}


def remember_fact(text: str, kind: str = "note", session_id: str = "") -> dict:
    """Save (or touch, on an exact-text repeat) one memory. Text is whitespace-
    normalised and capped at 500 chars; unknown kinds degrade to 'note'."""
    clean = " ".join(str(text or "").split())[:500]
    kind = str(kind or "").strip().lower()
    if kind not in MEMORY_KINDS:
        kind = "note"
    now = _now()
    with db._lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM oris_memory WHERE lower(text)=lower(?)", (clean,)
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE oris_memory SET updated_at=? WHERE id=?", (now, row["id"])
            )
            return {**dict(row), "updated_at": now, "created": False}
        mid = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO oris_memory (id,text,kind,session_id,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (mid, clean, kind, session_id or "", now, now),
        )
    return {
        "id": mid,
        "text": clean,
        "kind": kind,
        "session_id": session_id or "",
        "created_at": now,
        "updated_at": now,
        "created": True,
    }


def list_memories(query: str = "", limit: int = 20) -> list[dict]:
    """Newest-first memories, optionally substring-filtered on text/kind."""
    try:
        limit = max(1, min(int(limit or 20), 50))
    except (TypeError, ValueError):
        limit = 20
    with db._lock, _conn() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM oris_memory ORDER BY updated_at DESC, rowid DESC"
            )
        ]
    q = str(query or "").strip().lower()
    if q:
        rows = [r for r in rows if q in r["text"].lower() or q in r["kind"]]
    return rows[:limit]


def forget_fact(memory_id: str = "", text: str = "") -> dict | None:
    """Delete one memory by id (exact, or >=8-char prefix as shown in recall
    summaries) or by newest substring match on text. Returns it, or None."""
    memory_id = str(memory_id or "").strip()
    needle = str(text or "").strip().lower()
    with db._lock, _conn() as conn:
        row = None
        if memory_id:
            row = conn.execute(
                "SELECT * FROM oris_memory WHERE id=?", (memory_id,)
            ).fetchone()
            if row is None and len(memory_id) >= 8:
                row = conn.execute(
                    "SELECT * FROM oris_memory WHERE id LIKE ? ORDER BY updated_at DESC LIMIT 1",
                    (memory_id + "%",),
                ).fetchone()
        if row is None and needle:
            filler = {
                "the",
                "a",
                "an",
                "that",
                "about",
                "thing",
                "stuff",
                "please",
                "my",
                "it",
                "one",
            }
            core = " ".join(w for w in needle.split() if w not in filler)
            rows = conn.execute(
                "SELECT * FROM oris_memory ORDER BY updated_at DESC, rowid DESC"
            ).fetchall()
            row = next((r for r in rows if core and core in r["text"].lower()), None)
            if row is None and core:
                words = [w for w in core.split() if len(w) >= 4]
                row = next(
                    (
                        r
                        for r in rows
                        if words and all(w in r["text"].lower() for w in words)
                    ),
                    None,
                )
        if row is None:
            return None
        gone = dict(row)
        conn.execute("DELETE FROM oris_memory WHERE id=?", (gone["id"],))
    return gone


def _memory_context(limit: int = 20) -> str:
    """Prompt block of remembered facts ('' when nothing is remembered)."""
    rows = list_memories(limit=limit)
    if not rows:
        return ""
    lines = [f"- ({r['kind']}) {r['text']}" for r in rows]
    return (
        "Remembered facts from earlier chats (studio-wide memory; apply when "
        "relevant, explicit requests win):\n" + "\n".join(lines)
    )


def create_session(title: str = "") -> dict:
    sid = uuid.uuid4().hex
    now = _now()
    with db._lock, _conn() as conn:
        conn.execute(
            "INSERT INTO oris_sessions (id,title,created_at,updated_at) VALUES (?,?,?,?)",
            (sid, str(title or "")[:80], now, now),
        )
    return get_session(sid)


def get_session(session_id: str) -> dict | None:
    with db._lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM oris_sessions WHERE id=?", (session_id,)
        ).fetchone()
        if not row:
            return None
        msgs = conn.execute(
            "SELECT * FROM oris_messages WHERE session_id=? ORDER BY created_at ASC, rowid ASC",
            (session_id,),
        ).fetchall()
    messages = []
    for m in msgs:
        d = dict(m)
        d["steps"] = _loads_list(d.pop("steps_json"))
        d["attachments"] = [
            Path(str(p)).name
            for p in _loads_list(d.pop("attachments_json"))
            if p is not None and str(p)
        ]
        messages.append(d)
    return {**dict(row), "messages": messages}


def list_sessions(limit: int = 50) -> list[dict]:
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 50
    limit = max(1, min(limit, 200))
    with db._lock, _conn() as conn:
        rows = conn.execute(
            """SELECT s.*, COUNT(m.id) AS message_count FROM oris_sessions s
               LEFT JOIN oris_messages m ON m.session_id=s.id
               GROUP BY s.id ORDER BY s.updated_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def delete_session(session_id: str) -> bool:
    with db._lock, _conn() as conn:
        cur = conn.execute("DELETE FROM oris_sessions WHERE id=?", (session_id,))
        conn.execute("DELETE FROM oris_messages WHERE session_id=?", (session_id,))
        conn.execute("DELETE FROM oris_preferences WHERE session_id=?", (session_id,))
    safe = _safe_session_id(session_id)
    shutil.rmtree(config.DATA_DIR / "oris_uploads" / safe, ignore_errors=True)
    shutil.rmtree(
        config.DATA_DIR / "antwan_uploads" / safe, ignore_errors=True
    )  # Antwan-era uploads
    return cur.rowcount > 0


def _add_message(session_id, role, content, steps=None, attachments=None) -> dict:
    mid = uuid.uuid4().hex
    now = _now()
    with db._lock, _conn() as conn:
        conn.execute(
            "INSERT INTO oris_messages (id,session_id,role,content,steps_json,attachments_json,created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (
                mid,
                session_id,
                role,
                content,
                json.dumps(steps or []),
                json.dumps([str(p) for p in (attachments or [])]),
                now,
            ),
        )
        conn.execute(
            "UPDATE oris_sessions SET updated_at=? WHERE id=?", (now, session_id)
        )
    return {
        "id": mid,
        "session_id": session_id,
        "role": role,
        "content": content,
        "steps": steps or [],
        "attachments": [Path(p).name for p in (attachments or [])],
        "created_at": now,
    }


# --------------------------------------------------------------------------
# Local (rule-based) planner: fast, focused, offline.
# --------------------------------------------------------------------------
_AUDIO_OUT_EXTS = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac"}  # songs/soundtracks


def _clean_prompt(message: str) -> str:
    p = re.sub(
        r"^(abeg|help me|i wan|i want to|i want|make we|make una)\s+",
        "",
        message.strip(),
        flags=re.I,
    )
    p = re.sub(
        r"^(please\s+)?(make am|animate am|do am|make|create|generate|animate|recreate|remake|edit|restyle|transform|plan|copy)\b",
        "",
        p.strip(),
        flags=re.I,
    )
    p = re.sub(
        r"^(\d+[- ]shots?( storyboard)?|storyboard|script|shot list)\s+for\s+(an?|the)\s+",
        "",
        p.strip(),
        flags=re.I,
    )
    p = re.sub(
        r"^(a\s+)?(series|sequence)\s+of\s+(\d+\s+)?(videos?|clips?|shots?|parts?|episodes?)?\s*(about|of|showing)?\s*",
        "",
        p.strip(),
        flags=re.I,
    )
    p = re.sub(
        r"^(a|an|the)\s+(video|clip|film|movie|animation|image|picture|photo)\s+(of|about|showing)?\s*",
        "",
        p.strip(),
        flags=re.I,
    )
    p = re.sub(r"\s+(video|clip|film|movie|animation)\s*$", "", p.strip(), flags=re.I)
    return p.strip(" .") or message.strip()


def _has(msg: str, *words: str) -> bool:
    return any(w in msg for w in words)


def _shots_for(topic: str, shot_count: int, style_prompt: str = "") -> list[dict]:
    """Deterministic shot beats, shared by plan_shots and series generation."""
    n = max(1, min(int(shot_count or 1), 12))
    beats = [
        "wide establishing shot",
        "main action (the key moment)",
        "detail / close-up",
        "reaction or consequence",
        "final moment / hero shot",
    ]
    suffix = (
        f" — style: {style_prompt.strip()}"
        if style_prompt and style_prompt.strip()
        else ""
    )
    return [
        {"shot": i + 1, "prompt": f"{topic} — {beats[min(i, len(beats) - 1)]}{suffix}"}
        for i in range(n)
    ]


def local_plan(
    message: str, attachments: list[Path], context: dict | None = None
) -> dict:
    context = context or {}
    msg = message.lower().strip()
    kinds = {p.suffix.lower() for p in attachments}
    has_video = bool(kinds & {".mp4", ".mov", ".webm", ".mkv", ".avi", ".gif"})
    has_image = bool(kinds & {".png", ".jpg", ".jpeg", ".webp"})
    has_audio = bool(kinds & _AUDIO_OUT_EXTS)
    prompt = _clean_prompt(message)

    gen = {
        "resolution": context.get("resolution") or "832x480",
        "video_length": int(context.get("video_length") or 81),
        "seed": int(context.get("seed") if context.get("seed") is not None else -1),
        "negative_prompt": "",
    }
    m = re.search(r"(\d+)\s*(shots?|scenes?|videos?|parts?|episodes?)", msg)
    shot_count = (
        int(m.group(1))
        if m
        else (
            3
            if _has(msg, "storyboard", "script", " ad ", "film", "story", "series")
            else 1
        )
    )
    is_series = (
        _has(msg, "series", "sequence of", "episodes")
        or bool(m and shot_count > 1 and m.group(2) not in {"s"})
        and _has(msg, "series", "shots", "scenes", "videos", "parts", "episodes")
    )
    wants_plan = (
        _has(msg, "plan", "storyboard", "script", "shots", "shot list")
        or shot_count > 1
    )
    wants_gen = _has(
        msg,
        "make",
        "create",
        "generate",
        "animate",
        "recreate",
        "remake",
        "restyle",
        "edit",
        "transform",
        "turn ",
        "copy",
        "build",
    )

    # greetings / help
    if msg in {"hi", "hello", "hey", "how far"} or (
        _has(msg, "what can you do", "help me") and not wants_gen
    ):
        return {
            "reply": "Hi! I'm Oris — the model inside Antwan (our own agent). I discover a model/template, validate it, generate, then inspect and refine right here in this chat. Tell me what to make — e.g. "
            "'make a video of a cat on the moon', 'recreate the previous video as a neon night scene', "
            "'use the frame at 2 seconds from the last video and animate it', 'abeg make a video of a cat wey dey dance', or 'what templates do you have?'. "
            "Say 'always use VACE Edit for recreates' and I'll remember that default for this chat. "
            "Say 'remember that I prefer vertical reels' and I'll keep it across chats ('what do you remember?' lists them, 'forget ...' removes one).",
            "steps": [],
        }

    jm_early = re.search(r"[a-f0-9]{32}", msg)
    # template preferences (configured template per tool, per chat)
    if _has(msg, "forget", "clear", "remove") and _has(msg, "default"):
        return {
            "reply": "Forgetting this chat's default template — back to each mode's standard template.",
            "steps": [{"tool": "clear_default_template", "params": {}}],
        }
    _alias_tpl = template_by_alias(message) or template_for(detect_model_alias(message))
    if (
        _alias_tpl
        and (_has(msg, "always") or _has(msg, "default"))
        and _has(msg, "use", "using", "prefer", "template", "model")
    ):
        return {
            "reply": f"Got it — I'll use the '{_alias_tpl['name']}' template by default in this chat (naming another model/template in a request still wins).",
            "steps": [
                {
                    "tool": "set_default_template",
                    "params": {"template": _alias_tpl["name"]},
                }
            ],
        }
    if (
        _has(msg, "template", "templates")
        and _has(msg, "what", "which", "list", "show", "available", "your")
        and not _has(msg, "always", "default")
    ):
        return {
            "reply": "Here are the named templates I work with:",
            "steps": [{"tool": "list_templates", "params": {}}],
        }
    # studio-wide memory (all chats; per-chat defaults above keep priority)
    if _has(
        msg,
        "what do you remember",
        "what you remember",
        "wetin you remember",
        "show me wetin",
        "show memories",
        "list memories",
        "your memory",
        "recall",
    ) or ("remember" in msg and _has(msg, "what", "list", "show")):
        return {
            "reply": "Here's what I have remembered so far:",
            "steps": [{"tool": "recall_memory", "params": {}}],
        }
    _fm = re.search(r"\bforget (?:that |about )?(?P<what>.+)", message.strip(), re.I)
    if _fm and "default" not in msg and "template" not in msg:
        _what = _fm.group("what").strip().rstrip(".! ")
        if _what:
            return {
                "reply": f"Forgetting: {_what[:120]} — checking my memory for a match.",
                "steps": [{"tool": "forget_memory", "params": {"text": _what}}],
            }
    _rm = re.search(
        r"\bremember (?:that |to |say )?(?P<what>.+)", message.strip(), re.I
    )
    if _rm:
        _what = _rm.group("what").strip().rstrip(".! ")
        if _what:
            _kind = (
                "preference"
                if _has(_what.lower(), "prefer", "always", "like", "never", "default")
                else "note"
            )
            return {
                "reply": f"Got it — remembering: {_what[:200]}",
                "steps": [
                    {
                        "tool": "remember_memory",
                        "params": {"text": _what, "kind": _kind},
                    }
                ],
            }

    # regenerate a take (refine-in-conversation loop)
    if _has(
        msg, "regenerate", "redo", "another take", "new seed", "try again", "am again"
    ) and (
        _has(msg, "job", "take", "seed", "again", "it", "last", "latest") or jm_early
    ):
        return {
            "reply": "Making a new take of that job with a fresh seed — compare them in Jobs.",
            "steps": [
                {
                    "tool": "regenerate_job",
                    "params": {"job_id": jm_early.group(0) if jm_early else "latest"},
                }
            ],
        }
    # inspect a result's media details
    if _has(
        msg,
        "inspect",
        "dimensions",
        "duration",
        "how long is",
        "resolution of",
        "details of",
    ) and _has(msg, "result", "video", "job", "media", "output", "latest", "last"):
        return {
            "reply": "Inspecting that result for you.",
            "steps": [
                {
                    "tool": "inspect_media",
                    "params": {"job_id": jm_early.group(0) if jm_early else "latest"},
                }
            ],
        }
    # preflight validation
    if _has(
        msg,
        "validate",
        "preflight",
        "check settings",
        "will this work",
        "is this valid",
    ):
        v_mode = (
            "video_recreate"
            if _has(msg, "recreate", "edit", "restyle")
            else "image_to_video"
            if _has(msg, "animate", "image")
            else "text_to_video"
        )
        return {
            "reply": "Running a preflight check on those settings (nothing will generate):",
            "steps": [
                {
                    "tool": "validate_settings",
                    "params": {
                        "mode": v_mode,
                        "prompt": prompt,
                        "model_type": context.get("model_type")
                        or detect_model_alias(message)
                        or "",
                    },
                }
            ],
        }

    # cancel/delete a job (same safety rules as the Jobs UI buttons)
    if (
        re.search(r"\b(cancel|abort)\b", msg)
        and (jm_early or "job" in msg)
        or re.search(r"\bstop (the |this |that )?(latest |running )?job\b", msg)
    ):
        return {
            "reply": "Cancelling that job for you.",
            "steps": [
                {
                    "tool": "cancel_job",
                    "params": {"job_id": jm_early.group(0) if jm_early else "latest"},
                }
            ],
        }
    if re.search(
        r"\b(delete|remove|comot) (the |this |that )?(latest )?job\b", msg
    ) or (re.search(r"\b(delete|remove|comot)\b", msg) and jm_early):
        return {
            "reply": "Deleting that job and its files.",
            "steps": [
                {
                    "tool": "delete_job",
                    "params": {"job_id": jm_early.group(0) if jm_early else "latest"},
                }
            ],
        }

    # plural job listings ("what jobs failed?", "jobs with status succeeded?")
    # take list_jobs with a status filter; singular "the job" stays check_job.
    if (
        not re.search(r"[a-f0-9]{32}", msg)
        and (
            re.search(r"\bjobs\b", msg)
            or (re.search(r"\bvideos\b", msg) and _has(msg, "show", "list"))
        )
        and _has(
            msg, "what", "which", "list", "show", "all", "my", "recent", "how many"
        )
        and not re.search(r"\b(make|create|generate|animate)\b", msg)
    ):
        sm = re.search(
            r"\b(succeeded|completed|failed|cancelled|canceled|running|queued)\b", msg
        )
        lparams = (
            {
                "status": {"canceled": "cancelled", "completed": "succeeded"}.get(
                    sm.group(1), sm.group(1)
                )
            }
            if sm
            else {}
        )
        return {
            "reply": (
                f"Jobs with status {lparams['status']}:"
                if sm
                else "Here are your recent jobs."
            ),
            "steps": [{"tool": "list_jobs", "params": lparams}],
        }

    # status checks
    jm = re.search(r"[a-f0-9]{32}", msg)
    if (
        _has(
            msg,
            "status",
            "check",
            "result",
            "finish",
            "done?",
            "don ready",
            "ready?",
        )
        and (_has(msg, "job", "video") or jm)
        and not wants_gen
    ):
        return {
            "reply": "Checking that job for you.",
            "steps": [
                {
                    "tool": "check_job",
                    "params": {"job_id": jm.group(0) if jm else "latest"},
                }
            ],
        }
    if msg.strip() in {"status", "check latest job"} or _has(
        msg, "list jobs", "my jobs"
    ):
        return {
            "reply": "Here are your recent jobs.",
            "steps": [{"tool": "list_jobs", "params": {}}],
        }

    # model questions: discover / inspect models before generating
    alias_id = detect_model_alias(message)
    asks_about_models = _has(
        msg,
        "which model",
        "what model",
        "list models",
        "available models",
        "models can",
        "models for",
        "recommend a model",
    )
    if asks_about_models and not re.search(
        r"\b(make|create|generate)\b", msg
    ):  # \b: "recreate" must not count as "create"
        mode_guess = (
            "video_recreate"
            if _has(msg, "recreate", "edit", "restyle", "remake")
            else "image_to_video"
            if _has(msg, "animate", "image")
            else "text_to_video"
        )
        return {
            "reply": "Here are the WanGP models I can work with for that:",
            "steps": [{"tool": "list_models", "params": {"mode": mode_guess}}],
        }
    if (
        alias_id
        and _has(msg, "model info", "info about", "tell me about", "what is", "details")
        and _has(msg, "model", "vace", "bernini", "ltx", "wan", "h3", "krea")
    ):
        return {
            "reply": f"Here's what I know about `{alias_id}`:",
            "steps": [{"tool": "model_info", "params": {"model_type": alias_id}}],
        }

    steps: list[dict] = []
    if wants_plan and not (is_series and wants_gen):
        steps.append(
            {
                "tool": "plan_shots",
                "params": {"topic": prompt, "shot_count": max(shot_count, 1)},
            }
        )
    if not wants_gen and not wants_plan:
        # Plain description -> treat as a video request anyway (action first).
        wants_gen = True

    mode, model = (
        "text_to_video",
        context.get("model_type") or TEMPLATES["text_to_video"]["model_type"],
    )
    if _has(msg, "recreate", "restyle", "remake", "edit this", "transform") or (
        has_video and _has(msg, "same", "keep")
    ):
        mode, model = (
            "video_recreate",
            context.get("model_type") or TEMPLATES["video_recreate"]["model_type"],
        )
    elif has_image and _has(
        msg, "animate", "image", "picture", "move", "motion", "frame"
    ):
        mode, model = (
            "image_to_video",
            context.get("model_type") or TEMPLATES["image_to_video"]["model_type"],
        )
    elif has_video and not has_image:
        mode, model = (
            "video_recreate",
            context.get("model_type") or TEMPLATES["video_recreate"]["model_type"],
        )

    # Spoken model names steer the job ("use VACE...", "with LTX..."), like
    # picking a template. An explicit form/context model still wins.
    template_name = (template_for(model, mode) or {}).get("name", "")
    if not context.get("model_type") and alias_id:
        entry = find_model(alias_id)
        explicit_mode_words = _has(
            msg,
            "recreate",
            "restyle",
            "remake",
            "edit",
            "animate",
            "image",
            "photo",
            "picture",
        )
        if (
            entry
            and not explicit_mode_words
            and entry.get("mode") not in (None, "text_to_video")
        ):
            mode = entry[
                "mode"
            ]  # e.g. bare "use Bernini" -> recreate needs a reference video
        model = alias_id
        template_name = (template_for(model, mode) or {}).get(
            "name", ""
        ) or template_name

    # This chat's configured default template applies when the request names
    # no model/template itself (configured template first, explicit
    # requests win). Only same-mode defaults steer, like a per-tool setting.
    pref_tpl = (
        find_template(context.get("template")) if context.get("template") else None
    )
    if (
        pref_tpl
        and not alias_id
        and not context.get("model_type")
        and pref_tpl["mode"] == mode
    ):
        model, template_name = pref_tpl["model_type"], pref_tpl["name"]

    seconds = re.search(r"(\d+)\s*(?:s\b|sec|seconds)", msg)
    if seconds:
        gen["video_length"] = max(1, int(seconds.group(1)) * 24 + 1)  # ~24fps
    if _has(msg, "vertical", "9:16", "portrait", "reel", "shorts"):
        gen["resolution"] = "720x1280"
    elif _has(msg, "720p", "1280x720", "wide", "16:9"):
        gen["resolution"] = "1280x720"

    if wants_gen and is_series:
        steps.append(
            {
                "tool": "generate_series",
                "params": {
                    "topic": prompt,
                    "shot_count": max(shot_count, 2),
                    "mode": mode,
                    "model_type": model,
                    "template": template_name,
                    "style_prompt": str(context.get("style_prompt") or ""),
                    **gen,
                    "num_inference_steps": int(
                        context.get("num_inference_steps")
                        or TEMPLATES[mode]["num_inference_steps"]
                    ),
                },
            }
        )
    elif wants_gen:
        steps.append(
            {
                "tool": "generate_video",
                "params": {
                    "mode": mode,
                    "model_type": model,
                    "template": template_name,
                    "prompt": prompt,
                    **gen,
                    "num_inference_steps": int(
                        context.get("num_inference_steps")
                        or TEMPLATES[mode]["num_inference_steps"]
                    ),
                },
            }
        )
    reply = (
        "Here's my plan:"
        if wants_plan and not wants_gen
        else "On it — generating now:"
        if wants_gen
        else "Here's my plan:"
    )
    if mode == "video_recreate" and not has_video:
        reply = "I can recreate that video for you — attach the reference video to your next message and I'll start. "
    elif is_series and wants_gen:
        reply = f"🎞️ Series time — planned {max(shot_count, 2)} shots and queued them all in order (see Jobs)."
    elif wants_plan and wants_gen:
        reply += " I've planned the shots and queued shot 1; check it in Jobs, then tell me 'continue' for the next shot."
    if has_audio and wants_gen:
        names = ", ".join(
            p.name for p in attachments if p.suffix.lower() in _AUDIO_OUT_EXTS
        )
        reply += (
            f" Your audio ({names}) is attached to the job — after rendering I'll mix it onto"
            " the finished video (same filename; padded with silence if the song is shorter"
            " than the video)."
        )
    return {"reply": reply, "steps": steps}


# --------------------------------------------------------------------------
# Optional LLM planner (OpenAI-compatible: OpenAI, Ollama, LM Studio, ...)
# --------------------------------------------------------------------------
_LLM_HISTORY_MAX_MSGS = 6
_LLM_HISTORY_MAX_CHARS = 1500
_LLM_MESSAGE_MAX_CHARS = 6000


def _llm_history(history) -> list[dict]:
    """The last few turns for an LLM prompt: only well-shaped entries,
    roles restricted to user/assistant, each message size-bounded so one
    huge pasted message (or a giant stored reply) cannot blow up the
    request. The stored session itself is never truncated."""
    out = []
    for h in (history or [])[-_LLM_HISTORY_MAX_MSGS:]:
        if not isinstance(h, dict):
            continue
        role = h.get("role") if h.get("role") in ("user", "assistant") else "user"
        out.append(
            {
                "role": role,
                "content": str(h.get("content") or "")[:_LLM_HISTORY_MAX_CHARS],
            }
        )
    return out


def _llm_message(message) -> str:
    """The current user message as sent to the LLM (stored copy stays full)."""
    return str(message or "")[:_LLM_MESSAGE_MAX_CHARS]


def llm_configured() -> dict:
    return llm.configured()


def _llm_plan(message, attachments, history, context) -> dict | None:
    if not config.ORIS_LLM_MODEL:
        return None
    kinds = [p.suffix.lower().lstrip(".") for p in attachments]
    memory_ctx = _memory_context()
    system = (
        "You are Oris, our own video-creation agent working on WanGP models. Reply with ONLY JSON: "
        '{"reply": str, "steps": [{"tool": ..., "params": {...}}]}. '
        "Tools (name(params): purpose):\n" + tool_schema_text("general") + " "
        "Modes (video only): text_to_video, image_to_video, video_recreate. "
        "Users may write in Nigerian Pidgin or casual shorthand ('I wan make video', "
        "'video don ready?', 'abeg help me'); interpret the intent correctly, keep "
        "replies in clear simple English, and write generation prompts in plain English. "
        f"Attachments in this message (extensions): {kinds or 'none'}. "
        "video_recreate requires an attached video; image_to_video requires an attached image. "
        "Audio attachments (.mp3/.wav/.flac/.ogg/.m4a/.aac) are soundtracks: they ride along "
        "as job inputs and are mixed onto the finished video afterwards (same filename) — "
        "never plan recreate/i2v from audio alone. "
        "When unsure which model fits, use list_models first; use model_info to inspect a model_type. "
        "Prefer validate_settings before risky generation, inspect_media after a job to report details, "
        "regenerate_job for a new take, and list_templates/set_default_template for template questions and this chat's remembered default. You may set params.template to one of: "
        + ", ".join(t["name"] for t in NAMED_TEMPLATES)
        + ". "
        + (memory_ctx + " " if memory_ctx else "")
        + "Model ids available: bernini, vace_14B, minimax_h3_control_pruned, t2v_2_2, i2v_2_2, "
        "ltx2_25_22B_distilled. Keep steps valid; never invent job ids."
    )
    convo = [{"role": "system", "content": system}]
    convo.extend(_llm_history(history))
    convo.append({"role": "user", "content": _llm_message(message)})
    # Transport lives in app.llm (model chain + retries); we only prompt,
    # parse, and whitelist-filter the resulting plan here.
    data, model_used = llm.chat(convo, temperature=0.3)
    if data is None:
        return None  # chain exhausted -> local planner (handled by make_plan)
    try:
        content = data["choices"][0]["message"]["content"]
    except Exception:
        return None
    plan = llm.extract_json_object(content)
    if plan is None:
        return None
    steps = []
    for st in plan.get("steps") or []:
        if isinstance(st, dict) and st.get("tool") in TOOL_NAMES:
            params = st.get("params") if isinstance(st.get("params"), dict) else {}
            if params.get("mode", "text_to_video") not in MODES and "mode" in params:
                params["mode"] = "text_to_video"
            steps.append({"tool": st["tool"], "params": params})
    return {"reply": str(plan.get("reply") or "On it."), "steps": steps}, model_used


def make_plan(message, attachments, history=None, context=None) -> tuple[dict, str]:
    planned = _llm_plan(message, attachments, history or [], context or {})
    if planned is not None:
        plan, model_used = planned
        return plan, f"llm:{model_used}"
    return local_plan(message, attachments, context or {}), "local"


# --------------------------------------------------------------------------
# Tool execution
# --------------------------------------------------------------------------
def _params_int(params, key, default):
    raw = params.get(key) if params.get(key) is not None else default
    try:
        return int(raw)
    except (TypeError, ValueError):
        try:
            return int(float(raw))
        except Exception:
            return default


def _queue_job(
    session_id, mode, params, attachments, instance_id: str | None = None
) -> dict:
    model_type = str(
        params.get("model_type") or TEMPLATES.get(mode, {}).get("model_type", "")
    )
    scope = {"instance_id": instance_id} if instance_id else {}
    job = db.create_job(
        **scope,
        mode=mode,
        prompt=str(params.get("prompt") or ""),
        negative_prompt=str(params.get("negative_prompt") or ""),
        model_type=model_type,
        resolution=str(params.get("resolution") or "832x480"),
        video_length=_params_int(params, "video_length", 81),
        num_inference_steps=_params_int(
            params,
            "num_inference_steps",
            TEMPLATES.get(mode, {}).get("num_inference_steps", 30),
        ),
        seed=_params_int(params, "seed", -1),
        settings=params.get("settings")
        if isinstance(params.get("settings"), dict)
        else {},
        series_id=str(params.get("_series_id") or ""),
        series_title=str(params.get("_series_title") or ""),
        shot_index=_params_int(params, "_shot_index", 0),
        shot_count=_params_int(params, "_shot_count", 0),
    )
    dest_dir = db.job_dir(job["id"])
    dest_dir.mkdir(parents=True, exist_ok=True)
    copied = []
    for src in attachments:
        src = Path(src)
        if src.exists():
            dst = dest_dir / re.sub(r"[^A-Za-z0-9._-]", "_", src.name)
            if not dst.exists():
                shutil.copyfile(src, dst)
            copied.append(str(dst))
    db.update_job(job["id"], inputs=copied)
    return db.get_job(job["id"])


def _needs_input(mode: str, attachments: list[Path]) -> str | None:
    if mode == "video_recreate" and not any(
        p.suffix.lower() in {".mp4", ".mov", ".webm", ".mkv", ".avi", ".gif"}
        for p in attachments
    ):
        return "Attach the reference video to continue (recreate needs a source video)."
    if mode == "image_to_video" and not any(
        p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} for p in attachments
    ):
        return "Attach a start image to continue (image-to-video needs one)."
    return None


def generate_series_jobs(
    session_id: str, params: dict, attachments: list[Path]
) -> dict:
    """Plan a series and queue one job per shot, in order, on the normal queue.

    Returns {"status": "queued"|"needs_input", "series_id", "shots":[{shot,prompt,job_id}]}.
    Jobs carry series_id/shot_index so the UI can group them as one series.
    """
    params = _effective_params(params)
    explicit = params.pop(
        "shot_prompts", None
    )  # writer-supplied shots; never sent to the model as a setting
    topic = str(params.get("topic") or params.get("prompt") or "").strip()
    mode = params.get("mode") if params.get("mode") in MODES else "text_to_video"
    preflight = _preflight(mode, {**params, "prompt": topic}, attachments)
    if not preflight["ok"]:
        return {
            "status": "needs_input",
            "summary": " ".join(preflight["errors"]),
            "preflight": preflight,
            "series_id": "",
            "shots": [],
        }
    if explicit:
        suffix = (
            f" — style: {str(params.get('style_prompt') or '').strip()}"
            if str(params.get("style_prompt") or "").strip()
            else ""
        )
        shots = [
            {"shot": i + 1, "prompt": f"{text}{suffix}"}
            for i, text in enumerate(explicit)
        ]
    else:
        shots = _shots_for(
            topic,
            _params_int(params, "shot_count", 3),
            str(params.get("style_prompt") or ""),
        )
    series_id = uuid.uuid4().hex
    out_shots = []
    for shot in shots:
        job_params = {
            **params,
            "prompt": shot["prompt"],
            "_series_id": series_id,
            "_series_title": topic,
            "_shot_index": shot["shot"] - 1,
            "_shot_count": len(shots),
        }
        job = _queue_job(session_id, mode, job_params, attachments)
        out_shots.append({**shot, "job_id": job["id"]})
    return {
        "status": "queued",
        "series_id": series_id,
        "preflight": preflight,
        "summary": f"Queued series of {len(out_shots)} shot(s) for: {topic} — watch them in Jobs, in order.",
        "shots": out_shots,
    }


def record_series_message(
    session_id: str, topic: str, result: dict, attachments=None
) -> dict:
    """Persist a series generation as an assistant message (endpoint path)."""
    step = {
        "tool": "generate_series",
        "status": result.get("status", "queued"),
        "series_id": result.get("series_id", ""),
        "summary": result.get("summary", ""),
        "shots": result.get("shots", []),
    }
    return _add_message(
        session_id,
        "assistant",
        f"🎞️ {result.get('summary', 'Series queued.')}",
        steps=[step],
        attachments=attachments or [],
    )


_agent_session = None


def _live_session():
    """Cached WanGP API session for model discovery — api mode only, else None."""
    global _agent_session
    if config.WANGP_MODE != "api":
        return None
    if _agent_session is not None:
        return _agent_session
    root = config.WANGP_ROOT
    if not (root / "wgp.py").exists():
        return None
    import sys

    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from shared.api import init

        _agent_session = init(
            root=root,
            output_dir=config.OUTPUT_DIR / "_agent_discovery",
            cli_args=list(config.WANGP_CLI_ARGS or []),
            console_output=False,
        )
    except Exception:
        return None  # discovery is best-effort; the curated catalog still works
    return _agent_session


def _list_models(params: dict) -> dict:
    mode = params.get("mode") if params.get("mode") in MODES else None
    query = str(params.get("query") or "")
    curated = models_for_mode(mode, query)[:25]
    live_count, source = 0, "catalog"
    session = _live_session()
    if session is not None:
        try:
            metas = session.list_model_metadata(main_output="video", limit=50) or []
            live_count = len(metas)
            source = f"catalog + live WanGP metadata ({live_count} video models)"
        except Exception:
            pass
    return {
        "status": "done",
        "source": source,
        "models": curated,
        "summary": (
            f"{len(curated)} model(s)"
            + (f" for mode={mode}" if mode else "")
            + (f" matching '{query}'" if query else "")
            + f" [{source}]:\n"
            + "\n".join(
                f"• {m['model_type']} — {m['name']} ({m.get('mode', '')})"
                for m in curated
            )
        ),
    }


def _model_info(params: dict) -> dict:
    model_type = str(params.get("model_type") or "")
    entry = find_model(model_type)
    info: dict = {"model": entry, "live": {}}
    session = _live_session()
    if session is not None:
        live = {}
        for label, fn in (
            ("schema", session.get_model_schema),
            ("defaults", session.get_default_settings),
            ("availability", session.get_model_availability),
        ):
            try:
                val = fn(model_type)
                if isinstance(val, dict) and label == "defaults":
                    val = {"keys": sorted(val.keys())[:60]}  # keep chat trace readable
                live[label] = val
            except Exception as exc:
                live[label] = {"error": str(exc)[:160]}
        info["live"] = live
    if entry is None and not info["live"]:
        return {
            "tool": "model_info",
            "status": "error",
            "model_type": model_type,
            "summary": f"'{model_type}' is not in the verified catalog. Free-text model ids still "
            "work in jobs — copy the exact id from WanGP Export Settings for your install.",
            **info,
        }
    summary = (
        f"{model_type}: {entry['name']} ({entry.get('mode', '')})"
        if entry
        else f"{model_type} (live WanGP info)"
    )
    if info["live"]:
        summary += " — live schema/defaults/availability attached."
    return {
        "tool": "model_info",
        "status": "done",
        "model_type": model_type,
        "summary": summary,
        **info,
    }


def _resolve_template(params: dict, context: dict | None = None):
    """Template resolution: explicit template/model in the
    request wins, otherwise the mode's default template."""
    context = context or {}
    tpl = find_template(params.get("template") or context.get("template"))
    if tpl is None and params.get("prompt"):
        tpl = template_by_alias(params.get("prompt"))
    if tpl is None:
        tpl = template_for(
            params.get("model_type") or context.get("model_type"),
            params.get("mode") or context.get("mode"),
        )
    return tpl


def _effective_params(params: dict, context: dict | None = None) -> dict:
    """Merge template defaults -> form context -> explicit params.

    Precedence: "template defaults first" for the model's own
    generation defaults (esp. steps for distilled models), while anything
    the user actually asked for in this request (explicit params, values the
    planner derived from the message) always wins.
    """
    context = context or {}
    params = dict(params or {})
    tpl = _resolve_template(params, context)
    merged: dict = {}
    if tpl:
        merged.update(tpl["defaults"])
        merged.setdefault("mode", tpl["mode"])
        merged.setdefault("model_type", tpl["model_type"])
        merged["template"] = tpl["name"]
    # form/agent defaults fill gaps (resolution/length/seed), not steps:
    # a template's steps (e.g. 8 for distilled) beat a stale form value.
    for k in ("resolution", "video_length", "seed"):
        if merged.get(k) is None and context.get(k) is not None:
            merged[k] = context[k]
    for k, v in params.items():
        if v is not None and v != "":
            merged[k] = v
    if tpl:  # template identity survives unless user named another explicitly
        merged.setdefault("template", tpl["name"])
    return merged


def _preflight(mode: str, params: dict, attachments: list[Path]) -> dict:
    """Validate a generation request before queueing (preflight check)."""
    errors: list[str] = []
    warnings: list[str] = []
    need = _needs_input(mode, attachments)
    if need:
        errors.append(need)
    if mode not in MODES:
        errors.append(f"Unknown mode '{mode}' (use {sorted(MODES)}).")
    model_type = str(params.get("model_type") or "")
    entry = find_model(model_type) if model_type else None
    if not model_type:
        warnings.append(
            "No model_type set — the pipeline/WanGP default model will be used."
        )
    elif entry is None:
        warnings.append(
            f"'{model_type}' is not in the verified catalog (free-text ids are allowed; exact id comes from your WanGP install)."
        )
    elif (
        entry.get("mode")
        and mode in MODES
        and entry["mode"] != mode
        and mode != "text_to_video"
    ):
        warnings.append(
            f"Catalog mode for {model_type} is '{entry['mode']}', but request mode is '{mode}' — inputs may not match this model."
        )
    if mode == "text_to_video" and not str(params.get("prompt") or "").strip():
        errors.append("A prompt is required for text generation.")
    res = str(params.get("resolution") or "")
    m = re.match(r"(\d+)x(\d+)$", res)
    if res and not m:
        errors.append(f"Resolution must look like '832x480' (got '{res}').")
    elif m and (int(m.group(1)) > 1920 or int(m.group(2)) > 1920):
        warnings.append(
            f"Resolution {res} is very large — expect high VRAM/time on real models."
        )
    for _key, _label in (
        ("video_length", "video_length"),
        ("num_inference_steps", "num_inference_steps"),
    ):
        if params.get(_key) is not None:
            try:
                if int(float(params[_key])) < 1:
                    errors.append(
                        f"{_label} must be at least 1 (got {params[_key]!r})."
                    )
            except (TypeError, ValueError):
                errors.append(f"{_label} must be a number (got {params[_key]!r}).")
    if model_type == "ltx2_25_22B_distilled" and params.get(
        "num_inference_steps"
    ) not in (None, 8):
        warnings.append(
            f"LTX 2.5 Distilled is an 8-step model (requested {params.get('num_inference_steps')} steps)."
        )
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "mode": mode,
        "model_type": model_type,
        "template": params.get("template"),
    }


def _resolve_job(params: dict) -> dict | None:
    wanted = str(params.get("job_id") or "latest")
    if wanted != "latest":
        # An explicit id that doesn't match means NO job — silently falling
        # back to the latest would inspect/regenerate the wrong job.
        return _find_job(wanted)
    jobs = db.list_jobs(1)
    return jobs[0] if jobs else None


def _probe_media(path: Path) -> str:
    """Human media details: dimensions/fps/duration/size (graceful fallback)."""
    try:
        size = path.stat().st_size
    except Exception:
        return "file missing"
    size_s = f"{size/1024:.0f} KB" if size < 1024 * 1024 else f"{size/1024/1024:.1f} MB"
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        try:
            from PIL import Image

            with Image.open(path) as im:
                return f"{im.size[0]}x{im.size[1]} image · {size_s}"
        except Exception:
            return f"image · {size_s}"
    if path.suffix.lower() in _AUDIO_OUT_EXTS:
        dur_s = ""
        try:
            import subprocess as _sp

            from .pipeline import _ffmpeg_exe

            r = _sp.run(
                [_ffmpeg_exe(), "-i", str(path)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            dm = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", r.stderr or "")
            if dm:
                dur_s = f" · {int(dm.group(1)) * 3600 + int(dm.group(2)) * 60 + float(dm.group(3)):.1f}s"
        except Exception:
            pass
        return f"audio{dur_s} · {size_s}"
    try:
        import subprocess as _sp
        from .pipeline import _ffmpeg_exe

        r = _sp.run(
            [_ffmpeg_exe(), "-i", str(path)], capture_output=True, text=True, timeout=20
        )
        err = r.stderr or ""
        dur_m = (
            _DUR_RE.search(err)
            if (_DUR_RE := re.compile(r"Duration:\s*(\d+):(\d+):([\d.]+)"))
            else None
        )
        dur = (
            f" · {int(dur_m.group(1))*3600 + int(dur_m.group(2))*60 + float(dur_m.group(3)):.1f}s"
            if dur_m
            else ""
        )
        # skip codec hex tags like 0x31637661; require a Video: stream line first
        lines = err.splitlines()
        vline = next((ln for ln in lines if "Video:" in ln), err)
        cand = [
            (int(a), int(b))
            for a, b in re.findall(r"(\d{2,4})x(\d{2,4})", vline)
            if 16 <= int(a) <= 7680 and 16 <= int(b) <= 7680
        ]
        fm = re.search(r"([\d.]+)\s*fps", err)
        dims = (
            f"{cand[0][0]}x{cand[0][1]} · {fm.group(1)}fps"
            if cand and fm
            else f"{cand[0][0]}x{cand[0][1]}"
            if cand
            else "video"
        )
        return f"{dims}{dur} · {size_s}"
    except Exception:
        return f"video · {size_s}"


def execute_steps(
    session_id: str,
    steps: list[dict],
    attachments: list[Path],
    context: dict | None = None,
) -> list[dict]:
    results = []
    for st in steps:
        if not isinstance(st, dict):
            results.append(
                {
                    "tool": "(malformed)",
                    "status": "error",
                    "summary": f"Malformed step ignored: {st!r:.120}",
                }
            )
            continue
        tool, params = st.get("tool"), st.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        try:
            if tool == "plan_shots":
                topic = str(params.get("topic") or "video")
                shots = _shots_for(
                    topic,
                    _params_int(params, "shot_count", 3),
                    str(params.get("style_prompt") or ""),
                )
                results.append(
                    {
                        "tool": tool,
                        "status": "done",
                        "summary": f"Planned {len(shots)} shot(s) for: {topic}",
                        "shots": shots,
                    }
                )
            elif tool == "build_settings":
                params = _effective_params(params, context or {})
                mode = (
                    params.get("mode")
                    if params.get("mode") in MODES
                    else "text_to_video"
                )
                demo_job = {
                    "mode": mode,
                    "prompt": params.get("prompt", ""),
                    "negative_prompt": params.get("negative_prompt", ""),
                    "model_type": params.get("model_type", ""),
                    "resolution": params.get("resolution", "832x480"),
                    "video_length": _params_int(params, "video_length", 81),
                    "num_inference_steps": _params_int(
                        params, "num_inference_steps", 30
                    ),
                    "seed": _params_int(params, "seed", -1),
                    "settings": params.get("settings")
                    if isinstance(params.get("settings"), dict)
                    else {},
                }
                settings = build_settings(demo_job, attachments)
                results.append(
                    {
                        "tool": tool,
                        "status": "done",
                        "summary": "Settings preview (nothing generated)",
                        "settings": settings,
                    }
                )
            elif tool == "generate_video":
                params = _effective_params(params, context or {})
                mode = (
                    params.get("mode")
                    if params.get("mode") in MODES
                    else "text_to_video"
                )
                preflight = _preflight(mode, params, attachments)
                if not preflight["ok"]:
                    results.append(
                        {
                            "tool": tool,
                            "status": "needs_input",
                            "preflight": preflight,
                            "summary": " ".join(preflight["errors"]),
                        }
                    )
                    continue
                job = _queue_job(session_id, mode, params, attachments)
                warn = (
                    f" ⚠️ {'; '.join(preflight['warnings'])}"
                    if preflight["warnings"]
                    else ""
                )
                results.append(
                    {
                        "tool": tool,
                        "status": "queued",
                        "job_id": job["id"],
                        "preflight": preflight,
                        "summary": f"Queued job {job['id'][:8]}… · {mode} · {job['model_type'] or 'default model'} · template '{params.get('template', '')}' · '{job['prompt'][:60]}' — watch it in Jobs.{warn}",
                    }
                )
            elif tool == "generate_series":
                params = _effective_params(params, context or {})
                res = generate_series_jobs(session_id, params, attachments)
                results.append(
                    {
                        "tool": tool,
                        "status": res["status"],
                        "series_id": res.get("series_id", ""),
                        "preflight": res.get("preflight"),
                        "job_ids": [s["job_id"] for s in res.get("shots", [])],
                        "summary": res.get("summary", ""),
                        "shots": res.get("shots", []),
                    }
                )
            elif tool == "validate_settings":
                params = _effective_params(params, context or {})
                mode = (
                    params.get("mode")
                    if params.get("mode") in MODES
                    else "text_to_video"
                )
                preflight = _preflight(mode, params, attachments)
                demo_job = {
                    "mode": mode,
                    "prompt": params.get("prompt", ""),
                    "model_type": params.get("model_type", ""),
                    "resolution": params.get("resolution", "832x480"),
                    "video_length": _params_int(params, "video_length", 81),
                    "num_inference_steps": _params_int(
                        params, "num_inference_steps", 30
                    ),
                    "seed": _params_int(params, "seed", -1),
                    "settings": params.get("settings")
                    if isinstance(params.get("settings"), dict)
                    else {},
                }
                settings = build_settings(demo_job, attachments)
                bits = (
                    ["✅ ready"]
                    if preflight["ok"]
                    else ["❌ " + " ".join(preflight["errors"])]
                )
                if preflight["warnings"]:
                    bits.append("⚠️ " + "; ".join(preflight["warnings"]))
                results.append(
                    {
                        "tool": tool,
                        "status": "done" if preflight["ok"] else "error",
                        "summary": f"Preflight for {mode} · {params.get('model_type') or 'default model'}"
                        f" · template '{params.get('template', '')}': "
                        + " ".join(bits),
                        "preflight": preflight,
                        "settings": settings,
                    }
                )
            elif tool == "inspect_media":
                job = _resolve_job(params)
                if job is None:
                    results.append(
                        {
                            "tool": tool,
                            "status": "error",
                            "summary": "No job to inspect yet.",
                        }
                    )
                elif job["status"] != "succeeded" or not job.get("outputs"):
                    results.append(
                        {
                            "tool": tool,
                            "status": "done",
                            "job_id": job["id"],
                            "summary": f"Job {job['id'][:8]}… is {job['status']} — nothing to inspect yet.",
                        }
                    )
                else:
                    outs = []
                    for p in job.get("outputs", []):
                        pp = Path(p)
                        outs.append(
                            f"{pp.name} ({_probe_media(pp)})"
                            if pp.exists()
                            else f"{pp.name} (missing)"
                        )
                    results.append(
                        {
                            "tool": tool,
                            "status": "done",
                            "job_id": job["id"],
                            "summary": f"Inspected job {job['id'][:8]}… ({job['mode']}, {job['model_type'] or 'default'}): "
                            + "; ".join(outs),
                        }
                    )
            elif tool == "regenerate_job":
                old = _resolve_job(params)
                if old is None:
                    results.append(
                        {
                            "tool": tool,
                            "status": "error",
                            "summary": "No job to regenerate yet.",
                        }
                    )
                else:
                    new_seed = _params_int(params, "seed", int(time.time()) % 100000)
                    new_params = {
                        "prompt": old.get("prompt", ""),
                        "negative_prompt": old.get("negative_prompt", ""),
                        "model_type": old.get("model_type", ""),
                        "resolution": old.get("resolution", "832x480"),
                        "video_length": old.get("video_length", 81),
                        "num_inference_steps": old.get("num_inference_steps", 30),
                        "seed": new_seed,
                        "_series_id": old.get("series_id", ""),
                        "_series_title": old.get("series_title", ""),
                        "shot_index": old.get("shot_index", 0),
                        "shot_count": old.get("shot_count", 0),
                    }
                    old_inputs = [
                        Path(p) for p in old.get("inputs", []) if Path(p).exists()
                    ]
                    job = _queue_job(
                        session_id,
                        old.get("mode", "text_to_video"),
                        new_params,
                        old_inputs,
                    )
                    results.append(
                        {
                            "tool": tool,
                            "status": "queued",
                            "job_id": job["id"],
                            "summary": f"New take of job {old['id'][:8]}… queued as {job['id'][:8]}… (seed {new_seed}) — compare them in Jobs.",
                        }
                    )
            elif tool == "cancel_job":
                job = _resolve_job(params)
                if job is None:
                    wanted = str(params.get("job_id") or "latest")
                    results.append(
                        {
                            "tool": tool,
                            "status": "error",
                            "summary": f"No job matching '{wanted}' to cancel."
                            if wanted != "latest"
                            else "No jobs yet to cancel.",
                        }
                    )
                elif job["status"] == "queued":
                    db.update_job(
                        job["id"], status="cancelled", stage="Cancelled", progress=0
                    )
                    results.append(
                        {
                            "tool": tool,
                            "status": "done",
                            "job_id": job["id"],
                            "summary": f"Job {job['id'][:8]}… was queued — cancelled before it started.",
                        }
                    )
                elif job["status"] == "running":
                    from .queue_worker import request_cancel

                    request_cancel(job["id"])
                    db.update_job(job["id"], stage="Cancelling...")
                    results.append(
                        {
                            "tool": tool,
                            "status": "done",
                            "job_id": job["id"],
                            "summary": f"Job {job['id'][:8]}… is running — cancellation requested; it stops at the next checkpoint.",
                        }
                    )
                else:
                    results.append(
                        {
                            "tool": tool,
                            "status": "done",
                            "job_id": job["id"],
                            "summary": f"Job {job['id'][:8]}… is already {job['status']} — nothing to cancel.",
                        }
                    )
            elif tool == "delete_job":
                job = _resolve_job(params)
                if job is None:
                    wanted = str(params.get("job_id") or "latest")
                    results.append(
                        {
                            "tool": tool,
                            "status": "error",
                            "summary": f"No job matching '{wanted}' to delete."
                            if wanted != "latest"
                            else "No jobs yet to delete.",
                        }
                    )
                elif job["status"] == "running":
                    results.append(
                        {
                            "tool": tool,
                            "status": "error",
                            "job_id": job["id"],
                            "summary": f"Job {job['id'][:8]}… is running — cancel it first, then delete.",
                        }
                    )
                else:
                    shutil.rmtree(db.job_dir(job["id"]), ignore_errors=True)
                    shutil.rmtree(db.job_output_dir(job["id"]), ignore_errors=True)
                    db.delete_job(job["id"])
                    results.append(
                        {
                            "tool": tool,
                            "status": "done",
                            "job_id": job["id"],
                            "summary": f"Deleted job {job['id'][:8]}… and its files.",
                        }
                    )
            elif tool == "chain_jobs":
                src_id = (params.get("source_job_id") or "").strip()
                src = None
                if not src_id or src_id == "latest":
                    recent = [
                        j
                        for j in db.list_jobs(20)
                        if j["status"] == "succeeded" and (j.get("outputs") or [])
                    ]
                    src = recent[0] if recent else None
                    if src is None:
                        results.append(
                            {
                                "tool": tool,
                                "status": "error",
                                "summary": "No finished job with outputs to chain from yet.",
                            }
                        )
                else:
                    src = _find_job(src_id)
                    if src is None:
                        results.append(
                            {
                                "tool": tool,
                                "status": "error",
                                "summary": f"Source job {src_id} not found.",
                            }
                        )
                    elif src["status"] != "succeeded":
                        results.append(
                            {
                                "tool": tool,
                                "status": "error",
                                "summary": f"Source job {src['id'][:8]}… is {src['status']} — only a finished job can be chained from.",
                            }
                        )
                if src is not None and src["status"] == "succeeded":
                    outs = src.get("outputs") or []
                    prompt = (params.get("prompt") or src.get("prompt") or "").strip()
                    if not outs:
                        results.append(
                            {
                                "tool": tool,
                                "status": "error",
                                "summary": f"Source job {src['id'][:8]}… has no output files.",
                            }
                        )
                    elif not prompt:
                        results.append(
                            {
                                "tool": tool,
                                "status": "error",
                                "summary": "A prompt is required to chain a job.",
                            }
                        )
                    else:
                        new_job = db.create_job(
                            mode=params.get("mode") or "video_recreate",
                            prompt=prompt,
                            model_type=params.get("model_type")
                            or src.get("model_type")
                            or "",
                            resolution=params.get("resolution")
                            or src.get("resolution")
                            or "832x480",
                            video_length=src.get("video_length") or 81,
                            num_inference_steps=int(
                                params.get("steps")
                                or src.get("num_inference_steps")
                                or 24
                            ),
                            seed=-1,
                            # inputs are plain path strings (the worker and the
                            # API's _public_job both do Path(p) on them).
                            inputs=[str(outs[0])],
                        )
                        results.append(
                            {
                                "tool": tool,
                                "status": "queued",
                                "ok": True,
                                "job_id": new_job["id"],
                                "source_job_id": src["id"],
                                "summary": f"Chained job {new_job['id'][:8]}… from {src['id'][:8]}… ({new_job['mode']}).",
                            }
                        )
            elif tool == "wait_for_job":
                import time as _time

                jid = (params.get("job_id") or "").strip()
                if not jid or jid == "latest":
                    recent = db.list_jobs(1)
                    if not recent:
                        results.append(
                            {
                                "tool": tool,
                                "status": "error",
                                "summary": "No jobs found yet.",
                            }
                        )
                        break
                    jid = recent[0]["id"]
                timeout_s = max(1, min(int(params.get("timeout_s") or 30), 60))
                deadline = _time.monotonic() + timeout_s
                job = db.get_job(jid)
                if not job:
                    results.append(
                        {
                            "tool": tool,
                            "status": "error",
                            "summary": f"Job {jid} not found.",
                        }
                    )
                    break
                deleted = False
                while (
                    job["status"] not in TERMINAL_STATUSES
                    and _time.monotonic() < deadline
                ):
                    _time.sleep(0.5)
                    fresh = db.get_job(jid)
                    if fresh is None:
                        deleted = True  # deleted mid-wait: say so, don't spin
                        break
                    job = fresh
                if deleted:
                    results.append(
                        {
                            "tool": tool,
                            "status": "error",
                            "summary": f"Job {jid[:8]}… was deleted while waiting for it.",
                        }
                    )
                else:
                    finished = job["status"] in TERMINAL_STATUSES
                    results.append(
                        {
                            "tool": tool,
                            "status": "done",
                            "ok": job["status"] == "succeeded",
                            "job_id": job["id"],
                            "job_status": job["status"],
                            "outputs": job.get("outputs") or [],
                            "summary": f"Job {job['id'][:8]}… finished with status={job['status']} ({len(job.get('outputs') or [])} outputs)"
                            if finished
                            else f"Job {job['id'][:8]}… still {job['status']} after {timeout_s}s",
                        }
                    )
            elif tool == "list_presets":
                from . import presets as _presets

                mode = (params.get("mode") or "").strip() or None
                items = _presets.list_presets(mode)
                names = ", ".join(p["name"] for p in items)
                results.append(
                    {
                        "tool": tool,
                        "status": "done",
                        "ok": True,
                        "presets": items,
                        "summary": f"Antwan presets ({len(items)}): {names}",
                    }
                )
            elif tool == "list_templates":
                pref = _default_template(session_id)
                pub = [
                    {
                        "name": t["name"],
                        "mode": t["mode"],
                        "model_type": t["model_type"],
                        "defaults": t["defaults"],
                    }
                    for t in NAMED_TEMPLATES
                ]
                listing = "; ".join(
                    f"{t['name']} ({t['mode']} · {t['model_type']})" for t in pub
                )
                results.append(
                    {
                        "tool": tool,
                        "status": "done",
                        "templates": pub,
                        "default_template": pref or "",
                        "summary": f"Templates: {listing}. This chat's default: {pref or 'none (each mode uses its standard template)'}. Name a model or template in a request and it overrides the default.",
                    }
                )
            elif tool == "set_default_template":
                tpl = find_template(params.get("template"))
                if tpl is None:
                    results.append(
                        {
                            "tool": tool,
                            "status": "error",
                            "summary": f"Unknown template '{params.get('template', '')}' — ask 'what templates do you have?'.",
                        }
                    )
                else:
                    _set_preference(session_id, "default_template", tpl["name"])
                    results.append(
                        {
                            "tool": tool,
                            "status": "done",
                            "template": tpl["name"],
                            "summary": f"Default template for this chat set to '{tpl['name']}' ({tpl['mode']} · {tpl['model_type']}). I'll use it unless a request names another model/template.",
                        }
                    )
            elif tool == "clear_default_template":
                _clear_preference(session_id, "default_template")
                results.append(
                    {
                        "tool": tool,
                        "status": "done",
                        "summary": "Default template cleared for this chat — each mode uses its standard template again.",
                    }
                )
            elif tool == "remember_memory":
                text = str(params.get("text") or "").strip()
                if not text:
                    results.append(
                        {
                            "tool": tool,
                            "status": "error",
                            "summary": "Nothing to remember — tell me what to save, e.g. 'remember that I prefer vertical videos'.",
                        }
                    )
                else:
                    rec = remember_fact(text, str(params.get("kind") or ""), session_id)
                    verb = "Remembered" if rec["created"] else "Already remembered"
                    results.append(
                        {
                            "tool": tool,
                            "status": "done",
                            "memory_id": rec["id"],
                            "memory": rec,
                            "summary": f"{verb} ({rec['kind']}): {rec['text'][:120]} — kept across chats.",
                        }
                    )
            elif tool == "recall_memory":
                rows = list_memories(
                    str(params.get("query") or ""), _params_int(params, "limit", 20)
                )
                if rows:
                    lines = [
                        f"- ({r['kind']}) {r['text']} (id {r['id'][:8]}...)"
                        for r in rows
                    ]
                    summary = f"Remembered ({len(rows)}):\n" + "\n".join(lines)
                else:
                    summary = "I don't have anything remembered yet — say 'remember that ...' and I'll keep it across chats."
                results.append(
                    {
                        "tool": tool,
                        "status": "done",
                        "ok": True,
                        "memories": rows,
                        "summary": summary,
                    }
                )
            elif tool == "forget_memory":
                gone = forget_fact(
                    str(params.get("memory_id") or ""), str(params.get("text") or "")
                )
                if gone:
                    results.append(
                        {
                            "tool": tool,
                            "status": "done",
                            "memory_id": gone["id"],
                            "memory": gone,
                            "summary": f"Forgot ({gone['kind']}): {gone['text'][:120]}",
                        }
                    )
                else:
                    results.append(
                        {
                            "tool": tool,
                            "status": "error",
                            "summary": "No memory matches that — ask 'what do you remember?' to see the list.",
                        }
                    )
            elif tool == "list_models":
                r = _list_models(params)
                results.append(
                    {
                        "tool": tool,
                        "status": r["status"],
                        "summary": r["summary"],
                        "models": r["models"],
                    }
                )
            elif tool == "model_info":
                r = _model_info(params)
                results.append(
                    {
                        "tool": tool,
                        "status": r["status"],
                        "summary": r["summary"],
                        "model_type": r.get("model_type", ""),
                        "model": r.get("model"),
                        "live": r.get("live", {}),
                    }
                )
            elif tool == "check_job":
                wanted = str(params.get("job_id") or "latest")
                job = _resolve_job(params)
                if job is None:
                    summary = (
                        f"No job matching '{wanted}'."
                        if wanted != "latest"
                        else "No jobs yet."
                    )
                    results.append(
                        {"tool": tool, "status": "error", "summary": summary}
                    )
                else:
                    outs = [Path(p).name for p in job.get("outputs", [])]
                    results.append(
                        {
                            "tool": tool,
                            "status": "done",
                            "job_id": job["id"],
                            "summary": f"Job {job['id'][:8]}… is {job['status']}"
                            + (
                                f" · {job['progress']}% · {job['stage']}"
                                if job["status"] in {"running", "queued"}
                                else ""
                            )
                            + (f" · outputs: {', '.join(outs)}" if outs else "")
                            + (f" · error: {job['error']}" if job.get("error") else ""),
                        }
                    )
            elif tool == "list_jobs":
                limit = max(1, min(_params_int(params, "limit", 10), 25))
                # Accept the UI's word "completed" for the worker's "succeeded".
                status_filter = {"completed": "succeeded", "canceled": "cancelled"}.get(
                    str(params.get("status") or ""), str(params.get("status") or "")
                )
                recent = db.list_jobs(200 if status_filter else limit)
                if status_filter:
                    recent = [j for j in recent if j["status"] == status_filter][:limit]
                lines = [
                    f"{j['id'][:8]}… {j['status']} · {j['mode']} · {(j['prompt'] or '')[:40]}"
                    for j in recent
                ]
                label = (
                    f"Recent jobs with status {status_filter}:\n"
                    if status_filter
                    else "Recent jobs:\n"
                )
                results.append(
                    {
                        "tool": tool,
                        "status": "done",
                        "summary": label + ("\n".join(lines) if lines else "none yet"),
                    }
                )
            else:
                results.append(
                    {
                        "tool": str(tool),
                        "status": "error",
                        "summary": f"Unknown tool '{tool}' (ignored). Valid tools: {', '.join(sorted(TOOL_NAMES))}.",
                    }
                )
        except Exception as exc:  # a failed tool step must not kill the chat
            results.append(
                {"tool": str(tool), "status": "error", "summary": f"Tool failed: {exc}"}
            )
    return results


def call_tool(
    session_id: str,
    name: str,
    params: dict,
    attachments: list[Path],
    context: dict | None = None,
) -> dict:
    """Compose tools: run exactly one registered tool, return its result dict.

    The agent loop (and anything building on other tools) goes through here
    so dispatch, error containment and result shape stay identical."""
    return execute_steps(
        session_id, [{"tool": name, "params": params or {}}], attachments, context or {}
    )[0]


def run_script(
    session_id: str, source: str, profile: str = "general", context: dict | None = None
) -> dict:
    """Parse, check and run an Oris Script (see backend/app/oscript.py).

    Static checks run before anything is queued: syntax, scope, and whether each
    tool is allowed for the profile. Tool calls go through the normal dispatcher,
    so queued generations use the same serial job queue as chat.
    Returns {"ok": True, ...} on success; {"ok": False, "stage": "check"|"run", "error"}
    otherwise. "check" failures never touch the database or the queue."""
    prof = profile if profile in AGENT_PROFILES else "general"
    try:
        program = oscript.check(
            oscript.parse(source or ""), set(AGENT_PROFILES[prof]["tools"])
        )
    except oscript.ScriptError as exc:
        return {"ok": False, "stage": "check", "error": exc.to_dict()}

    ctx = context or {}
    trace: list[dict] = []

    def call(name: str, params: dict) -> dict:
        result = call_tool(session_id, name, params, [], ctx)
        trace.append({"tool": name, "params": params, "result": result})
        return result

    user_msg = _add_message(session_id, "user", "[script]\n" + (source or "").strip())
    try:
        out = oscript.run(program, call)
    except oscript.ScriptError as exc:
        steps = [dict(t["result"], tool=t["tool"]) for t in trace]
        _add_message(session_id, "assistant", f"Script stopped: {exc}", steps=steps)
        return {
            "ok": False,
            "stage": "run",
            "error": exc.to_dict(),
            "steps": steps,
            "user_message": user_msg,
        }

    steps = [dict(t["result"], tool=t["tool"]) for t in trace]
    reply = (
        out["reply"]
        or f"Script finished ({out['calls']} tool call{'s' if out['calls'] != 1 else ''})."
    )
    job_ids = [t["result"]["job_id"] for t in trace if t["result"].get("job_id")]
    if job_ids:
        reply += f" Job(s) started: {', '.join(j[:8] + '…' for j in job_ids)}."
    assistant_msg = _add_message(session_id, "assistant", reply, steps=steps)
    return {
        "ok": True,
        "reply": reply,
        "steps": steps,
        "stopped": out["stopped"],
        "user_message": user_msg,
        "assistant_message": assistant_msg,
    }


_VIDEO_OUT_EXTS = {
    ".mp4",
    ".mov",
    ".webm",
    ".mkv",
    ".avi",
    ".gif",
}  # WanGP may also return gifs
_IMAGE_OUT_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def _find_job(wanted: str) -> dict | None:
    job = db.get_job(wanted)
    if job is None:
        job = next((j for j in db.list_jobs(200) if j["id"].startswith(wanted)), None)
    return job


def _latest_output(kind: str, job_id: str | None = None) -> tuple[dict, Path] | None:
    """Media references: resolve 'the previous video/image' or a job id
    to that job's finished output file."""
    exts = _VIDEO_OUT_EXTS if kind == "video" else _IMAGE_OUT_EXTS
    jobs = [_find_job(job_id)] if job_id else db.list_jobs(200)
    for job in jobs:
        if not job or job.get("status") != "succeeded":
            continue
        for out in job.get("outputs", []):
            p = Path(out)
            if p.exists() and p.suffix.lower() in exts:
                return job, p
    return None


def _extract_frame(src: Path, dest: Path, seconds: float) -> bool:
    try:
        import subprocess as _sp
        from .pipeline import _ffmpeg_exe

        _sp.run(
            [
                _ffmpeg_exe(),
                "-y",
                "-ss",
                f"{seconds:.3f}",
                "-i",
                str(src),
                "-frames:v",
                "1",
                str(dest),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        return dest.exists() and dest.stat().st_size > 0
    except Exception:
        return False


def _resolve_reference(
    session_id: str, message: str, attachments: list[Path]
) -> tuple[list[Path], list[str]]:
    """Resolve media references in this message to real files:
    'the previous/last video/image', a named job's result, or 'the frame at
    2 seconds' of a video. Explicit attachments always win. Returns the
    (possibly extended) attachments plus human notes for the reply."""
    msg = message.lower()
    notes: list[str] = []
    jm = re.search(r"[a-f0-9]{32}", msg)
    ref_words = _has(msg, "previous", "last", "latest", "prior", "recent", "earlier")

    # --- frame references: "frame at 2 seconds" / "frame 48" (24fps) ---
    frame_sec: float | None = None
    fm = re.search(r"frame at\s*(\d+(?:\.\d+)?)\s*(seconds?|secs?|s\b)", msg)
    if fm:
        frame_sec = float(fm.group(1))
    elif _has(msg, "frame"):
        fm2 = re.search(r"\bframe\s+(\d{1,6})\b", msg)
        if fm2:
            frame_sec = int(fm2.group(1)) / 24.0
    if frame_sec is not None:
        src_job, src = None, None
        attached_videos = [
            p for p in attachments if p.suffix.lower() in _VIDEO_OUT_EXTS
        ]
        if attached_videos:
            src = attached_videos[0]
        else:
            hit = _latest_output("video", jm.group(0) if jm else None)
            if hit:
                src_job, src = hit
        if src is not None:
            dest = oris_upload_dir(session_id) / f"frame_{uuid.uuid4().hex[:8]}.png"
            if _extract_frame(src, dest, frame_sec):
                origin = (
                    f"job {src_job['id'][:8]}…" if src_job else "your attached video"
                )
                notes.append(
                    f"Using the frame at {frame_sec:g}s from {src.name} ({origin}) as the start image."
                )
                return [*attachments, dest], notes
            notes.append(f"I couldn't grab a frame at {frame_sec:g}s from {src.name}.")
            return list(attachments), notes

    # --- soundtrack references: "use that song / the audio again" ---------
    # A song attached earlier in this chat lives in the session upload dir;
    # re-attach the newest one instead of making the user re-upload it.
    if _has(msg, "song", "soundtrack", "audio", "music", "track") and not any(
        p.suffix.lower() in _AUDIO_OUT_EXTS for p in attachments
    ):
        try:
            audio_files = [
                p
                for p in oris_upload_dir(session_id).iterdir()
                if p.is_file() and p.suffix.lower() in _AUDIO_OUT_EXTS
            ]
            song = (
                max(audio_files, key=lambda p: p.stat().st_mtime)
                if audio_files
                else None
            )
        except OSError:
            song = None
        if song is not None:
            notes.append(
                f"Using {song.name} ({_probe_media(song)}) from this chat as the soundtrack."
            )
            attachments = [*attachments, song]

    # --- whole-result references (previous video/image, or job <id>) ---
    if attachments:
        return list(attachments), notes
    if _has(
        msg,
        "validate",
        "preflight",
        "regenerate",
        "inspect",
        "status",
        "check latest",
        "check job",
    ):
        return list(attachments), notes
    want_video = _has(
        msg,
        "video",
        "clip",
        "recreate",
        "restyle",
        "remake",
        "transform",
        "edit",
        "result",
        "output",
    )
    want_image = _has(msg, "image", "picture", "photo")
    if jm:
        order = (
            ["video", "image"] if (want_video or not want_image) else ["image", "video"]
        )
    elif ref_words and want_video:
        order = ["video", "image"]
    elif ref_words and want_image:
        order = ["image", "video"]
    else:
        return list(attachments), notes
    for kind in order:
        hit = _latest_output(kind, jm.group(0) if jm else None)
        if hit:
            job, p = hit
            ref = f"job {job['id'][:8]}…" if jm else f"the previous {kind}"
            notes.append(f"Using {p.name} from {ref} as your reference {kind}.")
            return [*attachments, p], notes
    return list(attachments), notes


def run_agent_loop(
    session_id: str,
    message: str,
    attachments: list[Path],
    history,
    context: dict | None,
    profile: str = "general",
    max_steps: int = 6,
    on_event=None,
    cancel_event=None,
):
    """Claude-style iterative tool-use loop: think -> tool -> observe -> ...

    The model chooses ONE tool call, sees the real result, then chooses the
    next call or finishes - instead of the single-shot planners, which must
    commit to a whole plan (and a reply) blind, before any tool has run.
    Tools come from the profile's registry slice (OpenCode-style agent
    composition); results are truncated into the transcript; needs_input
    short-circuits into a question; repeated tool errors stop the loop with
    a synthesis of what did happen. Returns (reply, steps, planner_label),
    or None to fall back to make_plan (no LLM model, or model never engaged).
    """
    if not config.ORIS_LLM_MODEL:
        return None
    if profile not in AGENT_PROFILES:
        profile = "general"

    def _emit(ev):
        if on_event is not None:
            try:
                on_event(ev)
            except Exception:
                pass

    allowed = AGENT_PROFILES[profile]["tools"]
    kinds = [p.suffix.lower().lstrip(".") for p in attachments]
    memory_ctx = _memory_context()
    system = (
        "You are Oris, our own video-creation agent working on WanGP models. "
        "You work in a loop: on each turn reply with ONLY one JSON object, either "
        '{"thought": "...", "tool": "<tool name>", "params": {...}} to call ONE tool, or '
        '{"thought": "...", "final": "your answer to the user"} to finish. '
        "After each tool call you will see its real result; use it to decide the next step. "
        f"Attachments in this message (extensions): {kinds or 'none'}. "
        "Modes (video only): text_to_video, image_to_video, video_recreate. "
        "Users may write in Nigerian Pidgin or casual shorthand ('I wan make video', "
        "'video don ready?', 'abeg help me'); interpret the intent correctly, keep "
        "replies in clear simple English, and write generation prompts in plain English. "
        "video_recreate requires an attached video; image_to_video requires an attached image. "
        "Audio attachments (.mp3/.wav/.flac/.ogg/.m4a/.aac) are soundtracks: they ride along "
        "as job inputs and are mixed onto the finished video afterwards (same filename) — "
        "never plan recreate/i2v from audio alone. "
        "Never invent job ids or model ids - discover them with list_jobs/list_models/check_job first "
        "when unsure, and reuse ids that appear in tool results. "
        "Only call tools that create or change things (generate_*, regenerate_job, cancel_job, delete_job, "
        "set/clear_default_template, remember_memory, forget_memory) when the user actually asked to create or change something; "
        "read-only tools are always safe. "
        "Prefer validate_settings before risky generation and inspect_media to report on a finished job. "
        "Template names you may pass as params.template: "
        + ", ".join(t["name"] for t in NAMED_TEMPLATES)
        + ". "
        + AGENT_PROFILES[profile]["prompt"]
        + (memory_ctx + "\n" if memory_ctx else "")
        + "\nTools available to you:\n"
        + tool_schema_text(profile)
    )
    convo = [{"role": "system", "content": system}]
    convo.extend(_llm_history(history))
    convo.append({"role": "user", "content": _llm_message(message)})
    steps: list[dict] = []
    final_text = ""
    model_used = None
    tool_calls = 0
    consecutive_errors = 0
    for _ in range(max_steps + 2):  # extra turns: the final answer after tool calls
        if cancel_event is not None and cancel_event.is_set():
            break  # user pressed stop: synthesize from observations so far
        data, used = llm.chat(convo, temperature=0.3)
        if data is None:
            break
        model_used = used or model_used
        try:
            content = data["choices"][0]["message"]["content"]
        except Exception:
            break
        decision = llm.extract_json_object(content)
        if decision is None:
            break
        if decision.get("thought"):
            _emit({"type": "thought", "text": str(decision["thought"])[:300]})
        final = str(decision.get("final") or "").strip()
        if final:
            final_text = final
            break
        tool = str(decision.get("tool") or "")
        params = (
            decision.get("params") if isinstance(decision.get("params"), dict) else {}
        )
        if "mode" in params and params.get("mode") not in MODES:
            params["mode"] = "text_to_video"
        if tool_calls >= max_steps:
            break  # step budget spent: synthesize from observations below
        if tool not in allowed:
            result = {
                "tool": tool or "(none)",
                "status": "error",
                "summary": f"Tool '{tool}' is not available to the {profile} agent. "
                f"Available: {', '.join(sorted(allowed))}.",
            }
            if decision.get("thought"):
                result["thought"] = str(decision["thought"])[:300]
            steps.append(result)
            _emit({"type": "tool", "step": result})
            consecutive_errors += 1
            convo.append(
                {
                    "role": "user",
                    "content": f"Tool result for {tool} (status error): {result['summary']}\n"
                    "Pick a valid tool or finish.",
                }
            )
            if consecutive_errors >= 2:
                break
            continue
        tool_calls += 1
        result = call_tool(session_id, tool, params, attachments, context or {})
        if decision.get("thought"):
            result["thought"] = str(decision["thought"])[:300]
        steps.append(result)
        _emit({"type": "tool", "step": result})
        if result.get("status") == "needs_input":
            final_text = result.get("summary") or "I need one more input to continue."
            break
        consecutive_errors = (
            consecutive_errors + 1 if result.get("status") == "error" else 0
        )
        convo.append(
            {
                "role": "user",
                "content": f"Tool result for {tool} (status {result.get('status')}): "
                f"{json.dumps(result, default=str)[:1500]}\n"
                'Decide the next step: another {"tool": ...} call or {"final": ...}.',
            }
        )
        if consecutive_errors >= 2:
            break
    if not steps and not final_text:
        return None  # model never engaged -> single-shot/local planner
    if not final_text:
        summaries = [
            str(st.get("summary") or "").strip() for st in steps if st.get("summary")
        ]
        final_text = (
            summaries[-1]
            if summaries
            else "Here's where things stand - check the Jobs panel."
        )
    return final_text, steps, f"llm-loop:{model_used or 'model'}"


def handle_message(
    session_id: str,
    message: str,
    attachments: list[Path] | None = None,
    context: dict | None = None,
    on_event=None,
    cancel_event=None,
) -> dict:
    session = get_session(session_id)
    if session is None:
        raise KeyError(session_id)
    message = str(message or "")
    attachments = [
        a if isinstance(a, Path) else Path(str(a)) for a in (attachments or [])
    ]
    history = session["messages"]
    if not session.get("title"):
        with db._lock, _conn() as conn:
            conn.execute(
                "UPDATE oris_sessions SET title=? WHERE id=?",
                (message.strip()[:60] or "New chat", session_id),
            )
    user_msg = _add_message(session_id, "user", message, attachments=attachments)
    ctx = dict(context or {})
    pref = _default_template(session_id)  # this chat's configured template
    if pref and not ctx.get("template"):
        ctx["template"] = pref
    attachments, ref_notes = _resolve_reference(session_id, message, attachments)
    # Claude way first: iterative tool-use loop (think -> tool -> observe)
    # when an LLM is configured; single-shot planners remain the fallback.
    profile = (
        ctx.get("agent_profile")
        if ctx.get("agent_profile") in AGENT_PROFILES
        else "general"
    )
    looped = run_agent_loop(
        session_id,
        message,
        attachments,
        history,
        ctx,
        profile,
        on_event=on_event,
        cancel_event=cancel_event,
    )
    if looped is not None:
        reply, results, planner = looped
    else:
        plan, planner = make_plan(message, attachments, history, ctx)
        results = execute_steps(session_id, plan.get("steps") or [], attachments, ctx)
        if on_event is not None:
            for _r in results:
                try:
                    on_event({"type": "tool", "step": _r})
                except Exception:
                    pass
        reply = plan.get("reply") or "On it."
    if ref_notes:
        reply = " ".join(ref_notes) + " " + reply
    job_ids = [r["job_id"] for r in results if r.get("job_id")]
    for r in results:
        job_ids.extend(r.get("job_ids") or [])
    if job_ids:
        reply += f" Job(s) started: {', '.join(j[:8] + '…' for j in job_ids)} (see Jobs panel)."
    if on_event is not None:
        try:
            on_event({"type": "final", "text": reply})
        except Exception:
            pass
    assistant_msg = _add_message(session_id, "assistant", reply, steps=results)
    return {
        "user_message": user_msg,
        "assistant_message": assistant_msg,
        "planner": planner,
        "steps": results,
    }
