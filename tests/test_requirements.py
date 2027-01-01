"""Guard the runtime/dev dependency split and the Python 3.11+ floor.

``httpx2`` is a test-only dependency (starlette's TestClient imports it;
plain ``httpx`` is a deprecated fallback there) and the app code imports
neither it nor pytest — so runtime installs must not pull them. The 3.11 floor
is real and load-bearing: the runtime dependency floors (fastapi, uvicorn,
pillow, imageio, python-multipart) all declare ``>=3.11``, so a 3.10 venv cannot
install at all.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _req_names(path):
    names = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        names.add(re.split(r"[<>=!~\[\s]", line)[0].lower())
    return names


def test_runtime_requirements_are_app_only():
    names = _req_names(ROOT / "backend" / "requirements.txt")
    assert {"fastapi", "uvicorn", "python-multipart"} <= names  # really parsed
    assert "httpx2" not in names and "pytest" not in names


def test_dev_requirements_cover_test_deps():
    dev = ROOT / "backend" / "requirements-dev.txt"
    text = dev.read_text(encoding="utf-8")
    names = _req_names(dev)
    assert {"pytest", "httpx2"} <= names
    assert "-r requirements.txt" in text  # builds on the runtime set


def test_ci_installs_dev_requirements():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pip install -r backend/requirements-dev.txt" in ci


def test_readme_documents_dev_requirements_and_python_floor():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "backend/requirements-dev.txt" in readme
    assert "pip install pytest httpx" not in readme  # stale plain-httpx advice
    assert "Python 3.11" in readme


def test_run_sh_guards_python_version():
    run_sh = (ROOT / "run.sh").read_text(encoding="utf-8")
    assert "version_info" in run_sh and "(3, 11)" in run_sh


def test_wedged_test_has_a_time_limit():
    """The 3.10 leg hung at the Tests step twice; silence was the only clue.

    pytest-timeout (dev-only, pinned) fails the test by name, and pyproject's
    faulthandler_timeout dumps the stacks if the signal cannot land.
    """
    dev = (ROOT / "backend" / "requirements-dev.txt").read_text(encoding="utf-8")
    pin = [ln.strip() for ln in dev.splitlines() if ln.strip().startswith("pytest-timeout")]
    assert pin, "pytest-timeout must be in requirements-dev.txt"
    assert "==" in pin[0], f"pin the timeout plugin: {pin[0]}"  # no silent upgrades

    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "timeout = 180" in pyproject
    assert "faulthandler_timeout" in pyproject


def test_ci_bounds_the_test_step_and_can_name_a_hang():
    """A hang must end the step in minutes AND leave a stack in the log.

    pytest-timeout covers tests; collection or a non-daemon thread holding the
    interpreter open after the summary is invisible to it, so the step is also
    wrapped in `timeout -s ABRT` with faulthandler armed.
    """
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "PYTHONFAULTHANDLER=1 timeout -s ABRT" in ci
    assert "timeout-minutes:" in ci
    # the annotation step reads the real output instead of re-running the suite
    assert "tee pytest.log" in ci
    assert "Fatal Python error" in ci
    # One annotation must carry the triage answer: how far the suite got (the
    # last PASSED line names the test the hang follows) and the crashed thread's
    # stack, since GitHub caps annotations and job logs are not always readable.
    assert "-v 2>&1 | tee pytest.log" in ci
    assert "tests completed:" in ci
    assert "Current thread 0x" in ci


def test_the_documented_floor_matches_what_the_dependencies_allow():
    """A README that promises 3.10 while every dependency needs 3.11 is a lie
    the first `pip install` exposes. CI's matrix starts at the floor, and the
    floors themselves are checked here so a bump cannot re-introduce the gap."""
    import re

    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    matrix = re.search(r"python-version: \[(.*?)\]", ci)
    assert matrix, "the backend matrix is gone"
    floors = [v.strip().strip('"') for v in matrix.group(1).split(",")]
    assert floors[0] == "3.11", floors  # the oldest supported interpreter

    req = (ROOT / "backend" / "requirements.txt").read_text(encoding="utf-8")
    run_sh = (ROOT / "run.sh").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "(3, 11)" in run_sh and "Python 3.11" in readme
    # no dependency floor may be a pre-release or an exact pin: ranges keep
    # security updates flowing while the floor stays testable
    for line in req.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        assert ">=" in line and "==" not in line, line
