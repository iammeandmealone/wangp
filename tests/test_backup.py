"""Backups taken while the studio is running.

``cp data/wangp.db`` is not a backup: WAL mode keeps committed data in a side
file, so a plain copy can restore torn — or lose the last minutes of job history.
The documented workaround was "stop the container", which nobody does on a busy
box. tools/backup.py drives SQLite's online backup API instead, so the snapshot
is consistent while the app keeps writing.
"""

import sqlite3
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import backup  # noqa: E402


def _make_db(path: Path, rows=1) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY, prompt TEXT)")
    for i in range(rows):
        conn.execute("INSERT INTO jobs VALUES (?, ?)", (f"j{i}", f"prompt {i}"))
    conn.commit()
    return conn


def _unpack(archive: Path, dest: Path) -> Path:
    dest.mkdir()
    with tarfile.open(archive) as tar:
        # `filter` exists from 3.12; set it only where it is understood
        if sys.version_info >= (3, 12):
            tar.extractall(dest, filter="data")
        else:
            tar.extractall(dest)
    return dest


def test_snapshot_is_consistent_while_a_writer_is_still_open(tmp_path):
    """The point of the backup API: committed-but-not-checkpointed data is in."""
    data = tmp_path / "data"
    data.mkdir()
    db = data / "wangp.db"
    live = _make_db(db, rows=1)  # keep the connection open: the app is "running"
    live.execute("INSERT INTO jobs VALUES ('late', 'written but not checkpointed')")
    live.commit()
    assert (data / "wangp.db-wal").is_file(), "the WAL sidecar is the whole point"

    out = tmp_path / "snap.db"
    size = backup.snapshot_db(db, out)
    assert size > 0
    restored = sqlite3.connect(out)
    try:
        assert restored.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
        assert (
            restored.execute("SELECT prompt FROM jobs WHERE id='late'").fetchone()[0]
            == "written but not checkpointed"
        )
    finally:
        restored.close()
        live.close()


def test_snapshot_refuses_a_missing_database(tmp_path):
    try:
        backup.snapshot_db(tmp_path / "nope.db", tmp_path / "out.db")
    except FileNotFoundError as exc:
        assert "no database" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("a missing database must not silently produce an archive")


def test_backup_writes_one_archive_with_the_db_at_the_root(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    db = data / "wangp.db"
    _make_db(db, rows=3).close()
    out = tmp_path / "backups" / "snap.tar.gz"

    result = backup.backup(data, out, quiet=True)
    assert out.is_file() and result["db_bytes"] > 0
    assert not list(out.parent.glob("*.partial")), "an interrupted write must not linger"

    with tarfile.open(out) as tar:
        names = tar.getnames()
    assert names == ["wangp.db"], names  # maps 1:1 onto DATA_DIR on restore

    # and the archive really restores to a working database
    extract = _unpack(out, tmp_path / "restore")
    restored = sqlite3.connect(extract / "wangp.db")
    try:
        assert restored.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 3
    finally:
        restored.close()


def test_with_media_adds_the_job_folders_but_not_scratch_space(tmp_path):
    data = tmp_path / "data"
    (data / "outputs" / "job-1").mkdir(parents=True)
    (data / "outputs" / "job-1" / "out.mp4").write_bytes(b"video")
    (data / "uploads" / "job-1").mkdir(parents=True)
    (data / "uploads" / "job-1" / "in.png").write_bytes(b"png")
    # scratch space the studio recreates on start belongs in no backup
    (data / "zip_tmp").mkdir()
    (data / "zip_tmp" / "half.zip").write_bytes(b"junk")
    _make_db(data / "wangp.db").close()
    out = tmp_path / "full.tar.gz"

    result = backup.backup(data, out, with_media=True, quiet=True)
    assert result["media_files"] == 2
    with tarfile.open(out) as tar:
        names = set(tar.getnames())
    assert {"wangp.db", "outputs/job-1/out.mp4", "uploads/job-1/in.png"} <= names
    assert not any(n.startswith("zip_tmp") for n in names)


def test_media_dirs_are_optional(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    _make_db(data / "wangp.db").close()
    out = tmp_path / "db-only.tar.gz"
    assert backup.backup(data, out, with_media=True, quiet=True)["media_files"] == 0
    with tarfile.open(out) as tar:
        assert tar.getnames() == ["wangp.db"]


def test_the_cli_says_what_to_do_when_the_data_dir_is_wrong(tmp_path, capsys):
    code = backup.main(["--data-dir", str(tmp_path / "nowhere"), "--out", str(tmp_path / "x.tar.gz")])
    assert code == 2
    assert "--data-dir" in capsys.readouterr().err
    assert not (tmp_path / "x.tar.gz").exists()


def test_the_cli_defaults_to_data_dir_env(tmp_path, monkeypatch):
    data = tmp_path / "studio-data"
    data.mkdir()
    _make_db(data / "wangp.db").close()
    monkeypatch.setenv("DATA_DIR", str(data))
    out = tmp_path / "from-env.tar.gz"
    assert backup.main(["--out", str(out), "--quiet"]) == 0
    assert out.is_file()


def test_the_runbook_tells_the_same_story_as_the_tool():
    """Ops docs drift faster than code: the command in DEPLOY.md must exist and
    the tool must keep doing what the paragraph promises."""
    root = Path(__file__).resolve().parents[1]
    doc = (root / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    assert "python tools/backup.py" in doc
    assert "--with-media" in doc
    assert "*.partial" in doc or ".partial" in doc
    # the two things the paragraph promises, which the tests above prove
    assert "online backup API" in doc
    assert "WAL" in doc
