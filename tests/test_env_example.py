"""Guard .env.example against drift from the env vars the backend reads.

Every name the backend reads (backend/app/*.py via os.environ/getenv and
the config/llm ``_env_*``/``_config_*`` helpers) must appear in
.env.example as an assignment line (commented or not), and every
documented backend name must actually be read — so a new knob cannot ship
undocumented and a dropped knob cannot linger in the example. Scope is
the backend only: run.sh, the Dockerfile/compose file and colab/ read
their own variables (PORT, ...); PORT_PUBLISH is compose-only.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_READ = re.compile(
    r"(?:environ\.get|getenv|environ\[|_env_int|_env_float|_path_from_env"
    r"|_workers_from_env|_config_int|_config_float)"
    r"\s*\(?\s*[\"']([A-Z][A-Z_0-9]{2,})[\"']"
)
_DOC = re.compile(r"^\s*#?\s*([A-Z][A-Z_0-9]*)\s*=", re.M)
# Interpolated by docker-compose.yml only; never read by backend code.
COMPOSE_ONLY = {"PORT_PUBLISH"}


def _read_names():
    names = set()
    for path in sorted((ROOT / "backend" / "app").glob("*.py")):
        names.update(_READ.findall(path.read_text(encoding="utf-8")))
    return names


def _documented_names():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(_DOC.findall(text))


def test_every_backend_env_var_is_documented():
    missing = _read_names() - _documented_names()
    assert (
        not missing
    ), f"read by backend/app but missing from .env.example: {sorted(missing)}"


def test_every_documented_var_is_read():
    stale = _documented_names() - _read_names() - COMPOSE_ONLY
    assert not stale, f"documented in .env.example but never read: {sorted(stale)}"


def test_deploy_doc_has_no_live_mode():
    deploy = (ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    # `live` was a dropped mode; the backend knows colab|cli|api|tela only
    # (pipeline.py raises on anything else).
    assert "`live`" not in deploy
