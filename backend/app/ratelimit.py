"""A small sliding-window rate limiter for the endpoints that cost money.

Two routes spend real resources per call and had no limit at all: Oris chat
(every message can be several LLM round-trips plus GPU jobs) and job creation
(each job occupies the GPU queue for minutes). One client — or a stuck UI
retry loop — could therefore drain an LLM budget, or fill the queue for
everyone else, with nothing but a valid key.

This is deliberately an in-process counter, not a distributed one: the studio is
documented as a single process (the boot-time requeue depends on it too), so a
lock and a deque per key are enough, with no Redis to operate.

The window is "the last N seconds", not a fixed bucket, so a client cannot send
a full allowance at 59.9 s and another at 60.1 s.
"""

from __future__ import annotations

import threading
import time
from collections import deque

# key -> timestamps of the hits still inside the window
_hits: dict[str, deque] = {}
_lock = threading.Lock()


def reset() -> None:
    """Forget every counter (tests, and a convenient ops escape hatch)."""
    with _lock:
        _hits.clear()


def _prune(q: deque, window: float, now: float) -> None:
    while q and now - q[0] >= window:
        q.popleft()


def check(key: str, limit: int, window: float = 60.0) -> float:
    """Record one hit for ``key``. Returns 0.0 if allowed, else seconds to wait.

    ``limit <= 0`` disables the limit. A rejected hit is NOT recorded, so a
    client that keeps hammering is not pushed further out — it gets the same
    honest "try again in N" until the window drains.
    """
    if limit <= 0:
        return 0.0
    now = time.monotonic()
    with _lock:
        q = _hits.setdefault(key, deque())
        _prune(q, window, now)
        if len(q) >= limit:
            return max(0.05, window - (now - q[0]))
        q.append(now)
        if not q:  # pragma: no cover - defensive, _prune keeps it non-empty
            del _hits[key]
        return 0.0


def hits(key: str, window: float = 60.0) -> int:
    """How many hits are inside the window right now (diagnostics/tests)."""
    now = time.monotonic()
    with _lock:
        q = _hits.get(key)
        if not q:
            return 0
        _prune(q, window, now)
        return len(q)


def forget(key: str) -> None:
    with _lock:
        _hits.pop(key, None)
