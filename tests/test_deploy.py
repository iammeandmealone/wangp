"""Deployment contracts: the container must not default to CPU processing,
must refuse to start open, must not bake secrets in, and must run as non-root."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_dockerfile_defaults_to_colab_and_runs_as_non_root():
    df = _read("Dockerfile")
    assert "WANGP_MODE=colab" in df
    assert "WANGP_MODE=live" not in df
    assert "USER antwan" in df and "--uid 10001" in df
    assert "HEALTHCHECK" in df and "/api/health" in df
    assert 'ENTRYPOINT ["/app/deploy/entrypoint.sh"]' in df
    # frontend is built in its own stage and copied in, not built at runtime
    assert "npm run build" in df and "COPY --from=web" in df


def test_secrets_never_enter_the_image():
    ignore = _read(".dockerignore").splitlines()
    for entry in (".env", "data", "WanGP", "credentials.json", "*.db"):
        assert entry in ignore, entry
    assert "!.env.example" in ignore
    assert ".env" in _read(".gitignore").splitlines()


def test_compose_has_no_gpu_reservation_and_no_inline_secrets():
    compose = _read("docker-compose.yml")
    assert "WANGP_MODE: ${WANGP_MODE:-colab}" in compose
    assert "WANGP_MODE: ${WANGP_MODE:-live}" not in compose
    assert "nvidia" not in compose
    assert "WANGP_API_KEY=" not in compose and "WANGP_COLAB_TOKEN=" not in compose
    assert "required: false" in compose  # .env is optional, not mandatory


def test_docs_match_the_contract():
    doc = _read("docs/DEPLOY.md")
    assert "WANGP_API_KEY" in doc and "refuses to start" in doc
    assert "WANGP_MODE` defaults to `colab`" in doc


@pytest.mark.skipif(shutil.which("sh") is None or os.name != "posix", reason="POSIX shell only")
class TestEntrypoint:
    script = str(ROOT / "deploy/entrypoint.sh")

    def _run(self, env):
        base = {"PATH": "/usr/bin:/bin"}
        return subprocess.run(["sh", self.script, "echo", "started"], env={**base, **env},
                              capture_output=True, text=True, timeout=20)

    def test_refuses_to_start_without_a_key(self):
        r = self._run({})
        assert r.returncode == 1
        assert "refusing to start without WANGP_API_KEY" in r.stderr
        assert "started" not in r.stdout

    def test_starts_with_a_key(self):
        r = self._run({"WANGP_API_KEY": "k" * 32, "WANGP_COLAB_URL": "https://bridge.example"})
        assert r.returncode == 0 and "started" in r.stdout

    def test_open_mode_needs_an_explicit_flag(self):
        assert self._run({"WANGP_ALLOW_OPEN": "1"}).returncode == 0
        assert self._run({"WANGP_ALLOW_OPEN": "0"}).returncode == 1

    def test_warns_when_colab_has_no_bridge_url(self):
        r = self._run({"WANGP_API_KEY": "k" * 32})
        assert r.returncode == 0
        assert "WANGP_COLAB_URL is empty" in r.stderr


def test_run_sh_is_executable_valid_bash_and_documented():
    import os
    import subprocess

    script = Path(__file__).resolve().parents[1] / "run.sh"
    assert os.access(script, os.X_OK)
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    assert "uvicorn backend.app.main:app" in script.read_text()
    assert "./run.sh" in (script.parent / "README.md").read_text()


def test_deploy_doc_covers_operations_not_just_first_start():
    """A first-start guide is not an ops runbook. The state paths it tells you
    to back up must be the ones the app actually writes."""
    doc = _read("docs/DEPLOY.md")
    # the three paths that hold all state (DATA_DIR/wangp.db, uploads, outputs;
    # spelled out rather than imported, since DATA_DIR is redirected per test run)
    for name in ("`DATA_DIR`", "wangp.db", "uploads/", "outputs/"):
        assert name in doc, name
    # backup/restore must say to stop the container (WAL copy), and rollback
    # must be described, otherwise an operator improvises at 3am
    assert "docker compose stop studio" in doc
    assert "Restore" in doc and "roll back" in doc.lower()
    # single-process assumption (the boot requeue would fight a second replica)
    assert "one process only" in doc.lower()
    # a runbook needs a symptom -> fix table
    assert "| Symptom | Cause | Fix |" in doc
    assert "workers_alive" in doc and "last_error" in doc
