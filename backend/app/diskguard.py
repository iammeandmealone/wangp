"""Keep the studio from filling its own disk.

Everything a render needs lands under DATA_DIR: the upload is copied into the
job, the renderer writes frames next to it, and the output stays until the job
is deleted. When the volume fills, the failure is not a clean 4xx — it is a
renderer dying mid-encode, or a half-written mp4 that gets served as if it were
finished. So the check happens before work starts, with an honest 507.

The threshold is deliberately about *starting* work: a job that would fit
comfortably is welcome even when the disk is tight.
"""

from __future__ import annotations

import shutil
from pathlib import Path


def free_bytes(path: str | Path) -> int:
    """Free space on the volume holding ``path`` (the nearest existing parent)."""
    p = Path(path)
    while True:
        try:
            return shutil.disk_usage(p).free
        except FileNotFoundError:
            if p.parent == p:  # pragma: no cover - no path exists at all
                raise
            p = p.parent


def shortfall(path: str | Path, min_free_bytes: int) -> int:
    """Bytes missing from the reserve, or 0 when there is room."""
    if min_free_bytes <= 0:
        return 0
    free = free_bytes(path)
    return max(0, min_free_bytes - free)
