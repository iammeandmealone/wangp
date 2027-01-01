"""Guard the runtime/dev dependency split and the Python 3.10+ floor.

``httpx2`` is a test-only dependency (starlette's TestClient imports it;
plain ``httpx`` is a deprecated fallback there) and the app code imports
neither it nor pytest — so runtime installs must not pull them. The 3.10
floor is real: ``backend/app/presets.py`` uses ``str | None`` annotations
at import time without ``from __future__ import annotations``.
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
    assert "pip install -c backend/constraints.txt -r backend/requirements-dev.txt" in ci


def test_readme_documents_dev_requirements_and_python_floor():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "backend/requirements-dev.txt" in readme
    assert "pip install pytest httpx" not in readme  # stale plain-httpx advice
    assert "Python 3.10" in readme


def test_run_sh_guards_python_version():
    run_sh = (ROOT / "run.sh").read_text(encoding="utf-8")
    assert "version_info" in run_sh and "(3, 10)" in run_sh


def test_constraints_pin_every_declared_dependency():
    # Every name in the requirement files has an exact pin, so CI and Docker
    # resolve the same versions (ranges alone let each run drift).
    pins = set()
    for raw in (ROOT / "backend" / "constraints.txt").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            assert "==" in line, line
            pins.add(re.split(r"[=;\s\[]", line)[0].lower())
    declared = _req_names(ROOT / "backend" / "requirements.txt") | _req_names(
        ROOT / "backend" / "requirements-dev.txt"
    )
    declared -= {"-r"}
    assert declared <= pins, sorted(declared - pins)


def test_every_pin_satisfies_its_declared_range():
    # A range bump (Dependabot raises floors in requirements.txt) must come with a
    # pin that meets it, or the install fails on the pinned Python.
    from packaging.requirements import Requirement
    from packaging.version import Version

    declared = {}
    for name in ("requirements.txt", "requirements-dev.txt"):
        for raw in (ROOT / "backend" / name).read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith(("#", "-")):
                req = Requirement(line)
                declared.setdefault(req.name.lower(), []).append(req.specifier)
    for raw in (ROOT / "backend" / "constraints.txt").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        pin = Requirement(line)
        (version,) = [s.version for s in pin.specifier]
        for spec in declared.get(pin.name.lower(), []):
            assert Version(version) in spec, f"{line} is outside {spec}"
