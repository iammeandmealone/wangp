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


def test_valid_identifiers_pass():
    for name in ["prompt", "video_length", "_private1", "x"]:
        assert db.sql_ident(name) == name


def test_hostile_or_malformed_names_are_rejected():
    # Splice attempts, SQL comments, empty/spaced names, a trailing newline
    # (\Z must stop it slipping through), and non-strings.
    for name in ["prompt=1, status", "id; DROP TABLE jobs", "name--", "1abc",
                 "", "a b", "x\n", None, 42]:
        with pytest.raises(ValueError):
            db.sql_ident(name)


def test_update_job_rejects_unknown_field_before_sql():
    # The allowlist already blocks this; the identifier check is the second line.
    with pytest.raises(ValueError):
        db.update_job("any-id", **{"status=1, id": "x"})
