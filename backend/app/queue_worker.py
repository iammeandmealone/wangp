"""Single-GPU FIFO worker: one generation at a time, like WanGP's own queue."""
from __future__ import annotations

import threading
import time
import traceback
from pathlib import Path

from . import config, db
from .pipeline import Cancelled, PipelineError, get_pipeline

_cancel_requested: set[str] = set()
_thread: threading.Thread | None = None
_stop = threading.Event()


def request_cancel(job_id: str) -> None:
    _cancel_requested.add(job_id)


def _is_cancelled(job_id: str) -> bool:
    return job_id in _cancel_requested


UNEXPECTED_FAILURE = (
    "Generation hit an unexpected error. Retry it; if it fails again, check the server log."
)


def failure_message(exc: BaseException) -> str:
    """What a user sees for a failed job. Our own PipelineError text is written for people;
    anything else (a bug, a missing binary) is logged in full but shown as a plain line."""
    from .pipeline import PipelineError

    if isinstance(exc, PipelineError):
        return str(exc)[:1000]
    return UNEXPECTED_FAILURE


def run_job(job: dict) -> None:
    job_id = job["id"]
    _cancel_requested.discard(job_id)
    db.update_job(job_id, status="running", progress=1, stage="Starting", error="")
    input_paths = [Path(p) for p in job.get("inputs", []) if Path(p).exists()]
    output_dir = db.job_output_dir(job_id)

    def progress_cb(pct: int, stage: str) -> None:
        db.update_job(job_id, progress=int(pct), stage=stage)

    try:
        outputs = get_pipeline().run(job, input_paths, output_dir, progress_cb, lambda: _is_cancelled(job_id))
        if _is_cancelled(job_id):
            raise Cancelled()
        db.update_job(job_id, status="succeeded", progress=100, stage="Done",
                      outputs=[str(p) for p in outputs])
    except Cancelled:
        db.update_job(job_id, status="cancelled", stage="Cancelled", progress=0)
    except Exception as exc:  # PipelineError or anything from WanGP
        traceback.print_exc()
        db.update_job(job_id, status="failed", stage="Failed", error=failure_message(exc))
    finally:
        _cancel_requested.discard(job_id)


def _loop() -> None:
    while not _stop.is_set():
        try:
            job = db.next_queued_job()
            if job is None:
                time.sleep(0.5)
                continue
            run_job(job)
        except Exception:
            # A transient DB error (locked/corrupt moment) must never kill
            # the worker thread — jobs would sit 'queued' forever, silently.
            traceback.print_exc()
            time.sleep(1)  # back off instead of busy-spinning on a persistent error


def worker_alive() -> bool:
    return _thread is not None and _thread.is_alive()


def start_worker() -> None:
    global _thread
    _stop.clear()
    if _thread and _thread.is_alive():
        return
    # Jobs left 'running' by a previous crash go back to queued.
    with db._lock, db.connect() as conn:
        conn.execute("UPDATE jobs SET status='queued', progress=0, stage='Queued' WHERE status='running'")
    _thread = threading.Thread(target=_loop, name="wangp-worker", daemon=True)
    _thread.start()


def stop_worker() -> None:
    _stop.set()
