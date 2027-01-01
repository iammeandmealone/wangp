#!/usr/bin/env python3
"""Take a consistent backup of a running studio.

``cp data/wangp.db backup.db`` is not a backup: the database runs in WAL mode, so
the committed state is split between ``wangp.db`` and ``wangp.db-wal``, and a
copy taken while a job is writing can restore to a torn state (or lose the last
minutes of job history). The documented answer is "stop the container first",
which nobody wants to do on a busy box.

SQLite's online backup API exists for exactly this: it copies page by page under
a read transaction, so the result is a consistent snapshot taken *while* the app
keeps writing. This tool drives it, then (optionally) adds the media directories
to the same archive.

    # database only, safe while the studio runs
    python tools/backup.py --data-dir data --out backups/antwan-2027-01-01.tar.gz

    # database + uploads + renders (the big one)
    python tools/backup.py --data-dir data --out backups/full.tar.gz --with-media

Restore = stop the studio, unpack, start it. The archive contains ``wangp.db``
at the root, so it maps 1:1 onto ``DATA_DIR``.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tarfile
import tempfile
import time
from pathlib import Path

# Directories under DATA_DIR that hold media (jobs keep their inputs and outputs
# there). Everything else in DATA_DIR is either the DB or scratch space the
# studio recreates on start.
MEDIA_DIRS = ("outputs", "uploads", "oris_uploads")


def snapshot_db(db_path: Path, dest: Path) -> int:
    """Copy ``db_path`` to ``dest`` through SQLite's backup API. Returns bytes."""
    db_path = Path(db_path)
    if not db_path.is_file():
        raise FileNotFoundError(f"no database at {db_path}")
    # Read-only source: a backup must never write to the live database, and the
    # backup API works fine against a read-only connection.
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    try:
        out = sqlite3.connect(str(dest))
        try:
            src.backup(out)
            out.commit()
        finally:
            out.close()
    finally:
        src.close()
    return dest.stat().st_size


def _add_file(tar: tarfile.TarFile, path: Path, arcname: str) -> None:
    # A file that vanishes mid-walk (a job finishing, a delete) must not abort
    # the whole backup: the DB is the part that has to be complete.
    try:
        tar.add(str(path), arcname=arcname, recursive=False)
    except FileNotFoundError:
        print(f"skipped (vanished): {arcname}", file=sys.stderr)


def _add_dir(tar: tarfile.TarFile, root: Path, arcname: str) -> int:
    added = 0
    if not root.is_dir():
        return 0
    for entry in sorted(root.rglob("*")):
        if not entry.is_file():
            continue
        rel = arcname / entry.relative_to(root)
        _add_file(tar, entry, str(rel))
        added += 1
    return added


def backup(
    data_dir: Path, out_path: Path, *, with_media: bool = False, quiet: bool = False
) -> dict:
    """Write one ``.tar.gz`` holding a consistent ``wangp.db`` (+ media)."""
    data_dir = Path(data_dir)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    with tempfile.TemporaryDirectory(prefix="antwan-backup-") as tmp:
        db_copy = Path(tmp) / "wangp.db"
        db_bytes = snapshot_db(data_dir / "wangp.db", db_copy)
        media_files = 0
        # Write next to the target and rename at the end: an interrupted backup
        # must not leave a half archive that looks restorable.
        partial = out_path.with_suffix(out_path.suffix + ".partial")
        with tarfile.open(partial, "w:gz") as tar:
            tar.add(str(db_copy), arcname="wangp.db")
            if with_media:
                for name in MEDIA_DIRS:
                    media_files += _add_dir(tar, data_dir / name, Path(name))
        os.replace(partial, out_path)
    result = {
        "archive": str(out_path),
        "db_bytes": db_bytes,
        "media_files": media_files,
        "archive_bytes": out_path.stat().st_size,
        "seconds": round(time.time() - started, 2),
    }
    if not quiet:
        print(
            f"wrote {result['archive']} ({result['archive_bytes'] // 1024} KiB): "
            f"database {db_bytes // 1024} KiB"
            + (f", {media_files} media files" if with_media else ", database only")
            + f" in {result['seconds']}s"
        )
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Consistent backup of an Antwan studio."
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("DATA_DIR", "data"),
        help="the studio's DATA_DIR (default: $DATA_DIR or ./data)",
    )
    parser.add_argument("--out", required=True, help="archive to write (.tar.gz)")
    parser.add_argument(
        "--with-media",
        action="store_true",
        help="also archive uploads/ and outputs/ (large, but a full restore)",
    )
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    try:
        backup(
            Path(args.data_dir),
            Path(args.out),
            with_media=args.with_media,
            quiet=args.quiet,
        )
    except FileNotFoundError as exc:
        print(
            f"{exc}. Pass --data-dir if the studio keeps its data elsewhere.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
