"""Config env parsing: a typo'd numeric env var must fall back to the
default, never crash startup with a ValueError at import time.

Covers the _env_int/_env_float helpers directly and a full module reload
with garbage values in the environment (the way a bad deploy env would
actually hit the app)."""

import importlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

from app import config  # noqa: E402


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("42", 42),
        (" 7 ", 7),
        ("0", 0),
        ("-5", -5),
        ("300.0", 300),
        ("", 9),
        ("abc", 9),
        ("4.5.6", 9),
        ("nan", 9),
        ("inf", 9),
        ("1e400", 9),  # float() overflows to inf -> int() OverflowError -> default
    ],
)
def test_env_int(monkeypatch, raw, expected):
    monkeypatch.setenv("TEST_ENV_INT_X", raw)
    assert config._env_int("TEST_ENV_INT_X", 9) == expected


def test_env_int_missing(monkeypatch):
    monkeypatch.delenv("TEST_ENV_INT_X", raising=False)
    assert config._env_int("TEST_ENV_INT_X", 9) == 9


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1.5", 1.5),
        ("2", 2.0),
        ("0", 0.0),
        ("-0.25", -0.25),
        ("", 0.5),
        ("abc", 0.5),
        ("nan", 0.5),  # non-finite would poison sleeps/deadlines downstream
        ("inf", 0.5),
        ("-inf", 0.5),
    ],
)
def test_env_float(monkeypatch, raw, expected):
    monkeypatch.setenv("TEST_ENV_FLOAT_X", raw)
    assert config._env_float("TEST_ENV_FLOAT_X", 0.5) == expected


def test_env_float_missing(monkeypatch):
    monkeypatch.delenv("TEST_ENV_FLOAT_X", raising=False)
    assert config._env_float("TEST_ENV_FLOAT_X", 0.5) == 0.5


def test_module_survives_garbage_numeric_env(monkeypatch):
    """The real-world case: deploy env has typos. Reloading the module (as a
    fresh process would) yields defaults instead of an import crash."""
    monkeypatch.setenv("WANGP_MAX_UPLOAD_MB", "abc")
    monkeypatch.setenv("WANGP_TIMEOUT_SECONDS", "zzz")
    monkeypatch.setenv("WANGP_COLAB_POLL_SECONDS", "nan")
    monkeypatch.setenv("WANGP_VALIDATE_TIMEOUT_SECONDS", "")
    monkeypatch.setenv("ORIS_LLM_MAX_RETRIES", "many")
    monkeypatch.setenv("ORIS_LLM_RETRY_BACKOFF_SECONDS", "soon")
    try:
        importlib.reload(config)
        assert config.MAX_UPLOAD_MB == 512
        assert config.WANGP_TIMEOUT_SECONDS == 0
        assert config.WANGP_COLAB_POLL_SECONDS == 2.0
        assert config.WANGP_VALIDATE_TIMEOUT_SECONDS == 300
        assert config.ORIS_LLM_MAX_RETRIES == 2
        assert config.ORIS_LLM_RETRY_BACKOFF_SECONDS == 0.5
    finally:
        monkeypatch.undo()
        importlib.reload(config)  # restore real values for later tests


def test_module_honors_valid_numeric_env(monkeypatch):
    monkeypatch.setenv("WANGP_MAX_UPLOAD_MB", "64")
    monkeypatch.setenv("WANGP_COLAB_POLL_SECONDS", "0.25")
    try:
        importlib.reload(config)
        assert config.MAX_UPLOAD_MB == 64
        assert config.WANGP_COLAB_POLL_SECONDS == 0.25
    finally:
        monkeypatch.undo()
        importlib.reload(config)
