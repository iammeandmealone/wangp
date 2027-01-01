"""Automation wiring: CI actually exercises the frontend, e2e is in CI,
dependencies/vendors update themselves, and releases are tag-driven.

These are source-level guards (like the frontend contract tests): the
workflows can't be executed from here, but their structure — job graph,
artifact hand-off, triggers — is the contract that keeps automation real.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GH = ROOT / ".github"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def ci():
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(_read(".github/workflows/ci.yml"))


@pytest.fixture(scope="module")
def release():
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(_read(".github/workflows/release.yml"))


@pytest.fixture(scope="module")
def dependabot():
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(_read(".github/dependabot.yml"))


def _triggers(doc) -> dict:
    # YAML 1.1 parses the bare key `on` as boolean True.
    return doc.get(True) or doc.get("on") or {}


def test_ci_builds_frontend_once_and_shares_dist(ci):
    jobs = ci["jobs"]
    assert {"frontend", "backend", "e2e"} <= set(jobs)
    # backend/e2e serve the real SPA: they must consume the frontend build
    for job in ("backend", "e2e"):
        assert jobs[job]["needs"] == "frontend"
        steps = " ".join(str(s.get("uses", "")) for s in jobs[job]["steps"])
        assert "download-artifact" in steps
    fe_steps = " ".join(str(s.get("uses", "")) for s in jobs["frontend"]["steps"])
    assert "upload-artifact" in fe_steps


def test_ci_runs_on_push_pr_and_nightly_and_cancels_stale(ci):
    triggers = _triggers(ci)
    assert "push" in triggers and "pull_request" in triggers
    assert triggers["schedule"][0]["cron"]  # nightly full run
    assert ci["concurrency"]["cancel-in-progress"] is True


def test_ci_e2e_starts_the_studio_and_runs_the_smoke(ci):
    steps = ci["jobs"]["e2e"]["steps"]
    runs = "\n".join(str(s.get("run", "")) for s in steps)
    assert "uvicorn backend.app.main:app" in runs
    assert "node smoke.mjs" in runs
    assert "/api/health" in runs  # waits for readiness before probing pages
    assert (
        "apt-get install" in runs
    )  # Chromium shared libs (libnss3 & friends) on clean runners


def test_dependabot_covers_all_ecosystems(dependabot):
    updates = dependabot["updates"]
    ecosystems = {u["package-ecosystem"] for u in updates}
    assert {"pip", "npm", "github-actions"} <= ecosystems
    directories = {u["directory"] for u in updates}
    assert {"/backend", "/frontend", "/e2e", "/"} <= directories


def test_release_is_tag_driven_with_generated_notes(release):
    triggers = _triggers(release)
    assert triggers["push"]["tags"] == ["v*"]
    steps = release["jobs"]["release"]["steps"]
    uses = " ".join(str(s.get("uses", "")) for s in steps)
    runs = "\n".join(str(s.get("run", "")) for s in steps)
    assert "action-gh-release" in uses
    assert "npm run build" in runs
    rel_step = next(s for s in steps if "action-gh-release" in str(s.get("uses", "")))
    assert rel_step["with"]["generate_release_notes"] is True


def test_automation_doc_is_present_and_honest():
    doc = _read("docs/AUTOMATION.md")
    for term in ("ci.yml", "dependabot", "release.yml", "run.sh", "colab_runner.py"):
        assert term in doc, term


def test_release_deploy_job_is_optional_and_secret_gated(release):
    deploy = release["jobs"]["deploy"]
    # no fixed target is assumed: the job only runs when DEPLOY_HOST is set
    assert "vars.DEPLOY_HOST" in str(deploy.get("if", ""))
    assert deploy["needs"] == "release"
    text = _read(".github/workflows/release.yml")
    assert "secrets.DEPLOY_SSH_KEY" in text  # key comes from secrets, never vars
    assert "rsync -az --delete frontend/dist/" in text
    assert "DEPLOY_RESTART_CMD" in text  # optional post-deploy restart hook


def test_precommit_config_covers_ruff_and_fast_tests():
    yaml = pytest.importorskip("yaml")
    cfg = yaml.safe_load(_read(".pre-commit-config.yaml"))
    hook_ids = {h["id"] for repo in cfg["repos"] for h in repo.get("hooks", [])}
    assert {
        "trailing-whitespace",
        "check-yaml",
        "ruff",
        "ruff-format",
        "backend-fast-tests",
    } <= hook_ids
    local = next(
        h
        for repo in cfg["repos"]
        if repo.get("repo") == "local"
        for h in repo["hooks"]
        if h["id"] == "backend-fast-tests"
    )
    assert "pytest" in local["entry"]
    assert "test_automation.py" in local["entry"]
    assert local.get("always_run") is True


def test_tela_gpu_workflow_is_manual_dispatch_on_self_hosted_gpu():
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load(_read(".github/workflows/tela-gpu.yml"))
    triggers = _triggers(doc)
    # manual only: no schedule/push triggers queueing for a runner that
    # may not exist
    assert set(triggers) == {"workflow_dispatch"}
    job = doc["jobs"]["verify"]
    runs_on = job["runs-on"]
    assert "self-hosted" in runs_on and "gpu" in runs_on
    runs = "\n".join(str(s.get("run", "")) for s in job["steps"])
    assert "verify_tela_gpu.sh" in runs


def test_tela_verify_script_gates_capability_and_renders():
    import shutil
    import subprocess

    script = _read("tools/verify_tela_gpu.sh")
    for term in (
        "compute_cap",
        "8.6",
        "8.9",
        "12.0",
        "doctor",
        "build_tela_command",
        "pull fl2va",
    ):
        assert term in script, term
    bash = shutil.which("bash")
    if bash:
        r = subprocess.run(
            [bash, "-n", str(ROOT / "tools" / "verify_tela_gpu.sh")],
            capture_output=True,
            text=True,
        )
        assert r.returncode == 0, r.stderr


def test_workflow_expressions_have_no_arithmetic():
    # GitHub Actions expressions have no arithmetic operators: a `*` inside
    # ${{ }} made tela-gpu.yml unparseable (dispatch rejected with 422 and a
    # path-named phantom failed run on every push). Convert in shell instead.
    # The pattern targets multiplication between operands; globs such as
    # hashFiles('**/*.lock') are not matched.
    for path in sorted((GH / "workflows").glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        for span in re.findall(r"\$\{\{(.*?)\}\}", text, re.S):
            assert not re.search(
                r"\*\s*[\w(]", span
            ), f"arithmetic-looking expression in {path.name}: {span.strip()!r}"
