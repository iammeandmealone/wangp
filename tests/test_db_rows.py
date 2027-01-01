"""Decoding a job row that was written by an older/broken build.

The three *_json columns are the only untyped storage in the schema, so a row
edited by hand (or by a build that wrote the wrong shape) has to decode to the
RIGHT empty value per column. ``outputs`` used to fall back to ``{}``, and every
``for p in job["outputs"]`` then iterated dict keys and produced nonsense paths.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")

from app import db  # noqa: E402


def _corrupt(job_id: str, column: str, raw: str) -> None:
    with db._lock, db.connect() as conn:
        conn.execute(f"UPDATE jobs SET {column}=? WHERE id=?", (raw, job_id))


def test_corrupt_json_decodes_to_the_right_empty_value_per_column():
    job = db.create_job(prompt="corrupt me", settings={"denoising_strength": 0.5})
    _corrupt(job["id"], "inputs_json", "not json")
    _corrupt(job["id"], "outputs_json", "{")  # truncated
    _corrupt(job["id"], "settings_json", "[1, 2, 3]")  # wrong shape entirely

    row = db.get_job(job["id"])
    assert row["inputs"] == []  # list
    assert row["outputs"] == []  # list, NOT {} (that iterated dict keys)
    assert row["settings"] == {}  # dict, NOT [1, 2, 3]
    # And the row is still usable by the code that walks those fields.
    assert [Path(p).name for p in row["outputs"]] == []


def test_wrong_shape_is_repaired_even_when_it_is_valid_json():
    job = db.create_job(prompt="wrong shape")
    _corrupt(job["id"], "outputs_json", json.dumps({"a": "/tmp/x.mp4"}))
    _corrupt(job["id"], "settings_json", json.dumps(["nope"]))
    row = db.get_job(job["id"])
    assert row["outputs"] == []
    assert row["settings"] == {}
