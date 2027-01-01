"""Dynamic SQL in db.py: only plain identifiers can reach statement text.

Run: python -m pytest tests/test_db_sql_safety.py -q
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")

from app import db  # noqa: E402


@pytest.mark.parametrize(
    "name",
    ["prompt", "video_length", "_private1", "x"],
)
def test_plain_identifiers_pass(name):
    assert db.sql_ident(name) == name


@pytest.mark.parametrize(
    "name",
    [
        "prompt=1, status",  # splice attempt
        "id; DROP TABLE jobs",
        "name--",
        "1abc",
        "",
        "a b",
        "x\n",  # \Z: a trailing newline must not slip through
        None,
        42,
    ],
)
def test_hostile_or_malformed_names_are_rejected(name):
    with pytest.raises(ValueError):
        db.sql_ident(name)


def test_update_job_rejects_unknown_field_before_sql():
    # The allowlist already blocks this; the identifier check is the second line.
    with pytest.raises(ValueError):
        db.update_job("any-id", **{"status=1, id": "x"})
