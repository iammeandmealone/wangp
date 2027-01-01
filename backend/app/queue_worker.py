"""Job worker pool: FIFO queue drained by config.WORKERS threads.

Default is 1 worker — the serial single-GPU behaviour (one generation at
time, like WanGP's own queue). Raise WANGP_WORKERS (max 8) only with
hardware to match: multiple GPUs / ample VRAM for cli mode, api mode, or
many independent flows. The Colab bridge still serializes generation on
its side, so extra Antwan workers there just parallelize polling/submit.
Jobs are claimed atomically (db.claim_next_job) so pool threads never
double-run a row."""

from __future__ import annotations

import threading
import time
import traceback
from pathlib import Path

from . import config, db
from .pipeline import Cancelled, PipelineError, get_pipeline, mix_soundtrack

_cancel_requested: set[str] = set()
_threads: list[threading.Thread] = []
_thread: threading.Thread | None = None  # compat alias: first pool thread
_stop = threading.Event()


def request_cancel(job_id: str) -> None:
    _cancel_requested.add(job_id)


def _is_cancelled(job_id: str) -> bool:
    return job_id in _cancel_requested


UNEXPECTED_FAILURE = "Generation hit an unexpected error. Retry it; if it fails again, check the server log."


def failure_message(exc: BaseException) -> str:
    """What a user sees for a failed job. Our own PipelineError text is written for people;
    anything else (a bug, a missing binary) is logged in full but shown as a plain line."""

    if isinstance(exc, PipelineError):
        return str(exc)[:1000]
    return UNEXPECTED_FAILURE


def run_job(job: dict) -> None:
    job_id = job["id"]
    _cancel_requested.discard(job_id)

    def progress_cb(pct: int, stage: str) -> None:
        db.update_job(job_id, progress=int(pct), stage=stage)

    try:
        # Everything is inside the try — including marking the job running:
        # a failure there (DB locked, output dir uncreatable) must land in
        # the failed handler below, not strand the job or escape to the
        # loop's generic catch with the real cause lost.
        db.update_job(job_id, status="running", progress=1, stage="Starting", error="")
        input_paths = [Path(p) for p in job.get("inputs", []) if Path(p).exists()]
        output_dir = db.job_output_dir(job_id)
        outputs = get_pipeline().run(
            job, input_paths, output_dir, progress_cb, lambda: _is_cancelled(job_id)
        )
        if _is_cancelled(job_id):
            raise Cancelled()
        # Soundtrack attached? Mix it onto the finished video (same output
        # filename) before recording the outputs — covers every adapter.
        notes: list[str] = []
        outputs = mix_soundtrack(input_paths, outputs, progress_cb, notes)
        # The job still succeeds (the video is delivered), but the user must
        # see that the audio they attached is missing from it.
        stage = f"Done ({notes[0]})" if notes else "Done"
        db.update_job(
            job_id,
            status="succeeded",
            progress=100,
            stage=stage,
            outputs=[str(p) for p in outputs],
        )
    except Cancelled:
        db.update_job(job_id, status="cancelled", stage="Cancelled", progress=0)
    except Exception as exc:  # PipelineError or anything from WanGP
        traceback.print_exc()
        db.update_job(
            job_id, status="failed", stage="Failed", error=failure_message(exc)
        )
    finally:
        _cancel_requested.discard(job_id)


def _configured_workers() -> int:
    try:
        count = int(getattr(config, "WORKERS", 1) or 1)
    except (TypeError, ValueError):
        count = 1
    return max(1, min(count, 8))


def _loop(worker_index: int = 0) -> None:
    while not _stop.is_set():
        try:
            job = db.claim_next_job()
            if job is None:
                time.sleep(0.5)
                continue
            run_job(job)
        except Exception:
            # A transient DB error (locked/corrupt moment) must never kill
            # the worker thread — jobs would sit 'queued' forever, silently.
            traceback.print_exc()
            time.sleep(1)  # back off instead of busy-spinning on a persistent error


def workers_alive() -> int:
    return sum(1 for t in list(_threads) if t.is_alive())


def worker_alive() -> bool:
    return workers_alive() > 0


def start_worker() -> None:
    global _thread, _threads
    _stop.clear()
    if workers_alive():
        return
    # Jobs left 'running' by a previous crash go back to queued. Best-effort:
    # a locked/unavailable DB here must not stop the pool from starting —
    # the threads can still claim queued jobs, and /api/health reports the
    # pool state. NOTE: this assumes the documented single-process launch
    # (run.sh); the requeue would resurrect jobs another process is running.
    try:
        with db._lock, db.connect() as conn:
            conn.execute(
                "UPDATE jobs SET status='queued', progress=0, stage='Queued' WHERE status='running'"
            )
    except Exception:
        traceback.print_exc()  # one failed requeue must not starve the pool
    _threads = []
    for i in range(_configured_workers()):
        t = threading.Thread(
            target=_loop, args=(i,), name=f"wangp-worker-{i + 1}", daemon=True
        )
        t.start()
        _threads.append(t)
    _thread = _threads[0] if _threads else None


def stop_worker() -> None:
    _stop.set()
    for t in list(_threads):
        t.join(timeout=5)
