"""Antwan Nodes — a Scratch-style block language for video pipelines.

A graph is an ordered stack of blocks. The first block is always the `start`
hat; the rest run top to bottom, like Scratch. Each block takes the current
media state and may change it:

    state := { prompt: text | null, media: path | null, kind: none|image|video }

Block kinds (see KINDS for the parameter schema):

    start               hat, must be first, once
    prompt(text)        sets the prompt used by later blocks
    generate(length, resolution)
                        text→video from the prompt. Needs kind=none.
                        Or image→video when the current media is an image.
                        Produces a video.
    frame(seconds)      extracts a still from the current video. Produces an image.
    chain(length, resolution)
                        re-makes the current video with the prompt (video→video).
    output              ends the graph. Needs media. Must be last.

Static rules (checked before anything runs; errors name the block index):
    R1  block 0 is `start`, and `start` appears nowhere else;
    R2  `output` is last and appears once;
    R3  each block's kind is known and its params pass the schema;
    R4  each block's input kind is allowed by the block (type checking);
    R5  generate/chain need a prompt set by an earlier `prompt` block;
    R6  at most MAX_BLOCKS blocks.

Execution is a single pass over the stack: no loops or recursion, so every
graph finishes. Each generation is queued through the normal job queue, so the
GPU still runs one job at a time. The executor is injected, which keeps this
module testable without a GPU.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

MAX_BLOCKS = 20
TERMINAL = ("succeeded", "failed", "cancelled")
RESOLUTIONS = ("640x360", "832x480", "1280x720")

KINDS: dict[str, dict] = {
    "start": {
        "label": "When started",
        "category": "events",
        "color": "#7c3aed",
        "params": [],
        "accepts": ("none",),
        "produces": "none",
    },
    "prompt": {
        "label": "Prompt",
        "category": "input",
        "color": "#0891b2",
        "params": [
            {
                "name": "text",
                "type": "text",
                "required": True,
                "max": 1000,
                "label": "What should the video show?",
            }
        ],
        "accepts": ("none", "image", "video"),
        "produces": "same",
    },
    "generate": {
        "label": "Generate video",
        "category": "make",
        "color": "#16a34a",
        "params": [
            {
                "name": "length",
                "type": "int",
                "default": 49,
                "min": 9,
                "max": 161,
                "label": "Frames",
            },
            {
                "name": "resolution",
                "type": "select",
                "default": "832x480",
                "options": list(RESOLUTIONS),
                "label": "Size",
            },
        ],
        "accepts": ("none", "image"),
        "produces": "video",
    },
    "frame": {
        "label": "Take a still",
        "category": "edit",
        "color": "#ea580c",
        "params": [
            {
                "name": "seconds",
                "type": "number",
                "default": 1.0,
                "min": 0,
                "max": 600,
                "label": "At second",
            }
        ],
        "accepts": ("video",),
        "produces": "image",
    },
    "chain": {
        "label": "Remake video",
        "category": "make",
        "color": "#2563eb",
        "params": [
            {
                "name": "length",
                "type": "int",
                "default": 49,
                "min": 9,
                "max": 161,
                "label": "Frames",
            },
            {
                "name": "resolution",
                "type": "select",
                "default": "832x480",
                "options": list(RESOLUTIONS),
                "label": "Size",
            },
        ],
        "accepts": ("video",),
        "produces": "video",
    },
    "output": {
        "label": "Finish",
        "category": "events",
        "color": "#171717",
        "params": [],
        "accepts": ("image", "video"),
        "produces": "none",
    },
}


class NodeError(Exception):
    def __init__(self, message: str, block: int | None = None):
        super().__init__(message if block is None else f"block {block + 1}: {message}")
        self.message = message
        self.block = block

    def to_dict(self) -> dict:
        return {"message": self.message, "block": self.block}


def _coerce(param: dict, raw: Any, index: int) -> Any:
    name = param["name"]
    if raw is None or raw == "":
        if param.get("required"):
            raise NodeError(f"{name} is required", index)
        return param.get("default")
    kind = param["type"]
    if isinstance(raw, bool):  # True/False are ints in Python, never valid input here
        raise NodeError(
            f"{name} must be a number"
            if kind in ("int", "number")
            else f"{name} is invalid",
            index,
        )
    try:
        if kind == "text":
            if not isinstance(raw, (str, int, float)):
                raise NodeError(f"{name} must be text", index)
            value = str(raw).strip()
            if param.get("required") and not value:
                raise NodeError(f"{name} is required", index)
            if len(value) > param.get("max", 1000):
                raise NodeError(
                    f"{name} is longer than {param.get('max', 1000)} characters", index
                )
            return value
        if kind == "int":
            value = int(raw)
        elif kind == "number":
            value = float(raw)
            if not math.isfinite(
                value
            ):  # NaN/inf: NaN comparisons are all False, slipping past min/max
                raise NodeError(f"{name} must be a number", index)
        elif kind == "select":
            value = str(raw)
            if value not in param["options"]:
                raise NodeError(
                    f"{name} must be one of {', '.join(param['options'])}", index
                )
            return value
        else:  # pragma: no cover - schema bug
            raise NodeError(f"unknown parameter type {kind}", index)
    except (TypeError, ValueError, OverflowError):
        raise NodeError(f"{name} must be a number", index)
    if "min" in param and value < param["min"]:
        raise NodeError(f"{name} must be at least {param['min']}", index)
    if "max" in param and value > param["max"]:
        raise NodeError(f"{name} must be at most {param['max']}", index)
    return value


def normalize(blocks: list[dict]) -> list[dict]:
    """Check the rules and return clean blocks {id, kind, params}. Raises NodeError."""
    if not isinstance(blocks, list) or not blocks:
        raise NodeError("a graph needs at least a start block")
    if len(blocks) > MAX_BLOCKS:
        raise NodeError(f"a graph can have at most {MAX_BLOCKS} blocks")
    clean: list[dict] = []
    for i, raw in enumerate(blocks):
        if not isinstance(raw, dict):
            raise NodeError("each block must be an object", i)
        kind = raw.get("kind")
        if not isinstance(kind, str) or kind not in KINDS:
            raise NodeError(f"unknown block kind {kind!r}", i)
        spec = KINDS[kind]
        given = raw.get("params") or {}
        if not isinstance(given, dict):
            raise NodeError("params must be an object", i)
        unknown = set(given) - {p["name"] for p in spec["params"]}
        if unknown:
            raise NodeError(
                f"unknown parameter {sorted(unknown, key=str)[0]!r} for {spec['label']}",
                i,
            )
        params = {
            p["name"]: _coerce(p, given.get(p["name"]), i) for p in spec["params"]
        }
        block_id = str(raw.get("id") or f"b{i}")
        if len(block_id) > 128:
            raise NodeError("block id is too long (max 128 characters)", i)
        clean.append({"id": block_id, "kind": kind, "params": params})

    # R1, R2: placement of hat and finish
    if clean[0]["kind"] != "start":
        raise NodeError("the first block must be 'When started'", 0)
    for i, b in enumerate(clean[1:], start=1):
        if b["kind"] == "start":
            raise NodeError("'When started' can only be the first block", i)
    outputs = [i for i, b in enumerate(clean) if b["kind"] == "output"]
    if len(outputs) > 1:
        raise NodeError("only one Finish block is allowed", outputs[1])
    if outputs and outputs[0] != len(clean) - 1:
        raise NodeError("Finish must be the last block", outputs[0])
    return clean


def check(blocks: list[dict]) -> dict:
    """Validate a graph. Returns {ok, blocks?, errors: [{message, block}]}; never raises."""
    try:
        clean = normalize(blocks)
    except NodeError as exc:
        return {"ok": False, "errors": [exc.to_dict()]}
    except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
        # normalize is written never to raise these for JSON-shaped input;
        # check() promises never to raise, so degrade to a plain
        # invalid-graph result instead of a 500 for the caller.
        return {"ok": False, "errors": [{"message": "invalid graph", "block": None}]}
    errors: list[dict] = []
    state = {"kind": "none", "prompt": None}
    for i, b in enumerate(clean):
        spec = KINDS[b["kind"]]
        if b["kind"] != "start" and state["kind"] not in spec["accepts"]:
            want = (
                " or ".join(spec["accepts"])
                if spec["accepts"] != ("none",)
                else "nothing"
            )
            gives = "no media" if state["kind"] == "none" else f"a {state['kind']}"
            errors.append(
                {
                    "message": f"{spec['label']} needs {want} from the block above; "
                    f"the block above gives {gives}",
                    "block": i,
                }
            )
        if b["kind"] in ("generate", "chain") and not state["prompt"]:
            errors.append(
                {
                    "message": f"{spec['label']} needs a Prompt block above it",
                    "block": i,
                }
            )
        state["kind"] = (
            spec["produces"] if spec["produces"] != "same" else state["kind"]
        )
        if b["kind"] == "prompt":
            state["prompt"] = b["params"]["text"]
    if clean[-1]["kind"] != "output":
        errors.append(
            {"message": "add a Finish block at the end", "block": len(clean) - 1}
        )
    return {"ok": not errors, "blocks": clean, "errors": errors}


class Executor(Protocol):
    def queue_video(
        self, mode: str, prompt: str, params: dict, attachments: list[str]
    ) -> str: ...
    def wait(self, job_id: str) -> dict: ...
    def still(self, video: str, seconds: float) -> str: ...


def run(
    blocks: list[dict], executor: Executor, log: Callable[[dict], None] | None = None
) -> dict:
    """Execute a checked graph. Returns {"output": {kind, path}, "steps": [...]}.

    Raises NodeError with the block index when a step fails. `log` receives one
    event per step, so a caller can show progress while the graph runs.
    """
    result = check(blocks)
    if not result["ok"]:
        first = result["errors"][0]
        raise NodeError(first["message"], first.get("block"))
    state: dict[str, Any] = {"kind": "none", "prompt": None, "media": None}
    steps: list[dict] = []

    def emit(event: dict) -> None:
        steps.append(event)
        if log:
            log(event)

    for i, b in enumerate(result["blocks"]):
        kind, p = b["kind"], b["params"]
        try:
            if kind == "start":
                emit({"block": i, "kind": kind, "status": "done"})
            elif kind == "prompt":
                state["prompt"] = p["text"]
                emit({"block": i, "kind": kind, "status": "done"})
            elif kind == "generate":
                mode = "image_to_video" if state["kind"] == "image" else "text_to_video"
                attachments = [state["media"]] if mode == "image_to_video" else []
                emit({"block": i, "kind": kind, "status": "queued", "mode": mode})
                job_id = executor.queue_video(mode, state["prompt"], p, attachments)
                job = executor.wait(job_id)
                state.update(kind="video", media=_first_output(job, i))
                emit(
                    {
                        "block": i,
                        "kind": kind,
                        "status": "done",
                        "job_id": job_id,
                        "output": state["media"],
                    }
                )
            elif kind == "chain":
                emit(
                    {
                        "block": i,
                        "kind": kind,
                        "status": "queued",
                        "mode": "video_recreate",
                    }
                )
                job_id = executor.queue_video(
                    "video_recreate", state["prompt"], p, [state["media"]]
                )
                job = executor.wait(job_id)
                state.update(kind="video", media=_first_output(job, i))
                emit(
                    {
                        "block": i,
                        "kind": kind,
                        "status": "done",
                        "job_id": job_id,
                        "output": state["media"],
                    }
                )
            elif kind == "frame":
                path = executor.still(state["media"], float(p["seconds"]))
                if not path:
                    raise NodeError("could not read a frame from that video", i)
                state.update(kind="image", media=path)
                emit({"block": i, "kind": kind, "status": "done", "output": path})
            elif kind == "output":
                emit(
                    {
                        "block": i,
                        "kind": kind,
                        "status": "done",
                        "output": state["media"],
                    }
                )
                return {
                    "output": {"kind": state["kind"], "path": state["media"]},
                    "steps": steps,
                }
        except NodeError as exc:
            if (
                exc.block is None
            ):  # e.g. executor timeout: name the block that was running
                raise NodeError(exc.message, i) from exc
            raise
        except Exception as exc:  # a step failed; report which block, keep the trace
            raise NodeError(str(exc)[:300] or exc.__class__.__name__, i) from exc
    return {"output": {"kind": state["kind"], "path": state["media"]}, "steps": steps}


def _first_output(job: dict, index: int) -> str:
    if job.get("status") != "succeeded":
        msg = job.get("error") or f"generation {job.get('status', 'failed')}"
        raise NodeError(str(msg)[:300], index)
    outputs = job.get("outputs")
    if not isinstance(outputs, (list, tuple)) or not outputs:
        raise NodeError("the generation produced no video", index)
    return str(outputs[-1])


# ---------------------------------------------------------------- default executor


class LiveExecutor:
    """Runs steps through the real job queue and frame extractor."""

    def __init__(
        self, instance_id: str | None, poll_s: float = 2.0, timeout_s: float = 60 * 60
    ):
        self.instance_id = instance_id
        try:
            self.poll_s = min(60.0, max(0.05, float(poll_s)))
        except (TypeError, ValueError):
            self.poll_s = 2.0
        try:
            self.timeout_s = max(0.0, float(timeout_s))
        except (TypeError, ValueError):
            self.timeout_s = 60 * 60

    def queue_video(
        self, mode: str, prompt: str, params: dict, attachments: list[str]
    ) -> str:
        from . import (
            oris,
        )  # local import: nodes stays importable without the agent stack

        job_params = {
            "prompt": prompt,
            "resolution": params.get("resolution", "832x480"),
            "video_length": params.get("length", 49),
        }
        job = oris._queue_job(
            "",
            mode,
            job_params,
            [Path(a) for a in attachments if a],
            instance_id=self.instance_id,
        )
        return job["id"]

    def wait(self, job_id: str) -> dict:
        from . import db

        deadline = time.monotonic() + self.timeout_s
        while True:
            job = db.get_job(job_id)
            if job is None:
                # deleted while queued/running: fail now, don't spin to deadline
                raise NodeError(
                    "the generation job was deleted before it finished", None
                )
            if job.get("status") in TERMINAL:
                return job
            if time.monotonic() > deadline:
                raise NodeError("the generation took too long", None)
            time.sleep(self.poll_s)

    def still(self, video: str, seconds: float) -> str:
        from . import oris

        dest = Path(video).with_name(f"{Path(video).stem}_at_{seconds:g}.png")
        ok = oris._extract_frame(Path(video), dest, seconds)
        return str(dest) if ok else ""


# ---------------------------------------------------------------- background runs


def start_run(
    instance_id: str, graph_id: str, blocks: list[dict], executor_factory=None
) -> dict:
    """Create a run record and execute the graph on a background thread.

    Progress is written to the run after every step, so the client can poll
    GET /api/nodes/runs/{id} while generations are queued and finished.
    """
    import threading
    from . import db

    run_row = db.create_run(instance_id, graph_id)
    make = executor_factory or (lambda: LiveExecutor(instance_id))

    def worker():
        steps: list[dict] = []

        def record(**kw) -> None:
            try:
                db.update_run(run_row["id"], **kw)
            except Exception:
                import traceback

                traceback.print_exc()  # couldn't persist progress/outcome; keep going

        def log(event: dict) -> None:
            steps.append(event)
            record(steps=steps)

        try:
            out = run(blocks, make(), log=log)
            record(status="succeeded", steps=steps, output=out["output"])
        except NodeError as exc:
            record(status="failed", steps=steps, error=exc.to_dict())
        except Exception:  # never leave a run stuck in "running"
            import traceback

            traceback.print_exc()
            record(
                status="failed",
                steps=steps,
                error={
                    "message": "The Flow hit an unexpected error. Try again; "
                    "if it fails again, check the server log.",
                    "block": None,
                },
            )

    threading.Thread(
        target=worker, name=f"node-run-{run_row['id'][:8]}", daemon=True
    ).start()
    return db.get_run(run_row["id"], instance_id)


# ---------------------------------------------------------------- schedules
#
# A saved flow may carry a cron schedule ("0 9 * * 1-5"): the scheduler
# thread below fires it — through the same start_run path a manual Run
# uses, so scheduled runs get full run records, progress and errors.
# Semantics: standard 5-field cron (minute hour day-of-month month
# day-of-week; day-of-week 0-7 with 0/7 = Sunday; when BOTH day fields are
# restricted, a day matches if EITHER matches). A slot missed while the
# studio was down fires once on the next tick (no burst catch-up), and a
# slot that comes due while that flow is already running is skipped.


_CRON_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))  # dow allows 7=Sunday


def _parse_cron_field(text: str, lo: int, hi: int) -> frozenset | None:
    values: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            return None
        step = 1
        base = part
        if "/" in part:
            base, _, step_s = part.partition("/")
            if not step_s.isdigit() or int(step_s) <= 0:
                return None
            step = int(step_s)
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, _, b = base.partition("-")
            if not (a.isdigit() and b.isdigit()):
                return None
            start, end = int(a), int(b)
        elif base.isdigit():
            start = end = int(base)
        else:
            return None
        if start < lo or end > hi or start > end:
            return None
        values.update(range(start, end + 1, step))
    return frozenset(values) if values else None


def parse_cron(expr):
    """Parse a 5-field cron expression. Returns
    (minutes, hours, doms, months, dows, dom_restricted, dow_restricted)
    as frozensets + flags, or None when the expression is invalid."""
    if not isinstance(expr, str):
        return None
    fields = expr.split()
    if len(fields) != 5:
        return None
    parsed = []
    for text, (lo, hi) in zip(fields, _CRON_RANGES):
        vals = _parse_cron_field(text, lo, hi)
        if vals is None:
            return None
        parsed.append(vals)
    dows = frozenset(0 if v == 7 else v for v in parsed[4])
    return (*parsed[:4], dows, fields[2] != "*", fields[4] != "*")


def _cron_dow(dt: datetime) -> int:
    return (dt.weekday() + 1) % 7  # python Mon=0..Sun=6 -> cron Sun=0..Sat=6


def _day_matches(parsed, dt: datetime) -> bool:
    _, _, doms, months, dows, dom_restricted, dow_restricted = parsed
    if dt.month not in months:
        return False
    dom_ok = dt.day in doms
    dow_ok = _cron_dow(dt) in dows
    if dom_restricted and dow_restricted:
        return dom_ok or dow_ok  # standard cron OR rule
    return dom_ok and dow_ok


def cron_matches(parsed, dt: datetime) -> bool:
    minutes, hours = parsed[0], parsed[1]
    return dt.minute in minutes and dt.hour in hours and _day_matches(parsed, dt)


def next_run(expr, after: datetime) -> datetime | None:
    """The first minute-aligned datetime matching `expr` strictly after
    `after` (searched up to ~4 years out, so Feb 29 schedules resolve;
    impossible expressions like Feb 30 return None). Naive `after` is
    treated as UTC."""
    parsed = parse_cron(expr) if isinstance(expr, str) else expr
    if parsed is None:
        return None
    if after.tzinfo is None:
        after = after.replace(tzinfo=timezone.utc)
    minutes, hours = sorted(parsed[0]), sorted(parsed[1])
    day = after.date()
    for _ in range(1466):
        base = datetime(day.year, day.month, day.day, tzinfo=after.tzinfo)
        if _day_matches(parsed, base):
            for h in hours:
                for m in minutes:
                    cand = base.replace(hour=h, minute=m)
                    if cand > after:
                        return cand
        day += timedelta(days=1)
    return None


def _parse_iso(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def next_run_for_graph(graph: dict, now: datetime | None = None) -> str | None:
    """ISO time of the graph's next scheduled run (for display), or None
    when scheduling is off/invalid. Computed from the last consumed slot
    (or the graph's last save), shown as the next future slot."""
    if not graph.get("schedule_enabled") or not graph.get("schedule_cron"):
        return None
    now = now or datetime.now(timezone.utc)
    anchor = (
        _parse_iso(graph.get("schedule_last_run_at") or graph.get("updated_at") or "")
        or now
    )
    nxt = next_run(graph["schedule_cron"], max(anchor, now))
    return nxt.isoformat() if nxt else None


def tick_schedules(now: datetime | None = None) -> list[str]:
    """Fire every due scheduled graph once. Returns the fired graph ids.

    Due = the next cron slot after the last consumed marker (or the graph's
    last save) is <= now. The marker advances to `now` BEFORE firing, so
    any number of missed slots produce exactly one catch-up fire, and a
    crash or an overlapping run can never burst-fire; a graph already
    running skips its slot. Invalid graphs still go through start_run,
    which records the failure on the run like a manual attempt.
    """
    from . import db

    now = now or datetime.now(timezone.utc)
    fired: list[str] = []
    for graph in db.list_scheduled_graphs():
        try:
            parsed = parse_cron(graph.get("schedule_cron") or "")
            if parsed is None:
                continue  # stored invalid (save validates; defensive)
            anchor = (
                _parse_iso(
                    graph.get("schedule_last_run_at") or graph.get("updated_at") or ""
                )
                or now
            )
            slot = next_run(parsed, anchor)
            if slot is None or slot > now:
                continue
            db.mark_schedule_fired(graph["id"], now.isoformat())
            if db.graph_has_running_run(graph["id"]):
                continue
            verdict = check(graph["blocks"])
            blocks = verdict["blocks"] if verdict["ok"] else graph["blocks"]
            start_run(graph["instance_id"], graph["id"], blocks)
            fired.append(graph["id"])
        except Exception:
            import traceback

            traceback.print_exc()  # one bad graph must not starve the rest of this tick
    return fired


_scheduler_thread = None
_scheduler_stop = None  # created lazily so module import stays side-effect free


def _scheduler_loop() -> None:
    import traceback

    while not _scheduler_stop.is_set():
        try:
            tick_schedules()
        except Exception:
            traceback.print_exc()
        _scheduler_stop.wait(20)


def start_scheduler() -> None:
    global _scheduler_thread, _scheduler_stop
    import threading

    if _scheduler_stop is None:
        _scheduler_stop = threading.Event()
    _scheduler_stop.clear()
    if _scheduler_thread and _scheduler_thread.is_alive():
        return
    _scheduler_thread = threading.Thread(
        target=_scheduler_loop, name="node-scheduler", daemon=True
    )
    _scheduler_thread.start()


def scheduler_alive() -> bool:
    return bool(_scheduler_thread and _scheduler_thread.is_alive())


def stop_scheduler() -> None:
    if _scheduler_stop is not None:
        _scheduler_stop.set()
