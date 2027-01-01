"""Shared test setup.

Tests run with WANGP_MODE=live. The product no longer has a live/procedural
pipeline, so register the test-only stand-in under that name here. The product
code never sees it.
"""
import atexit
import os
import shutil
import sys
import tempfile

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("WANGP_MODE", "live")
# Always isolate the tests from the real data dir: data/credentials.json (saved
# Setup values) and data/wangp.db must never change what the tests see or write.
_TEST_DATA = tempfile.mkdtemp(prefix="wangp-tests-")
atexit.register(shutil.rmtree, _TEST_DATA, ignore_errors=True)
os.environ["DATA_DIR"] = _TEST_DATA

from app import pipeline  # noqa: E402
from fake_live_pipeline import FakeLivePipeline  # noqa: E402

pipeline._PIPELINES["live"] = FakeLivePipeline


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    """Every test starts with a full allowance.

    The suite posts far more jobs and chat messages per minute than a human
    would, all in the `default` studio, so the in-process limiter would start
    failing unrelated tests. The limiter's own tests set a low limit on
    purpose.
    """
    from app import ratelimit

    ratelimit.reset()
    yield
    ratelimit.reset()
