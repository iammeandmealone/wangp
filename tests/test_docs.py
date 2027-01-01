"""Guard the tela research doc: verdict + Colab GPU caveats stay documented."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_tela_research_doc_present():
    doc = (ROOT / "docs" / "TELA.md").read_text(encoding="utf-8")
    assert "sfumato-ai/tela" in doc
    assert "sm_75" in doc and "T4" in doc  # Colab-arch caveat
    # adapter + stub tests are implemented, but the doc must not claim more
    # than that: no GPU proof yet (steps 1-2 install, step 5 real-GPU run open)
    assert "TelaPipeline" in doc and "not GPU-proven" in doc
    assert "tela pull" in doc and "--vram-budget" in doc


def test_readme_frontend_paths_are_current():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "frontend/src/main.tsx" in readme
    # every frontend source is .ts/.tsx now; .jsx refs are stale renames
    assert ".jsx" not in readme


def test_readme_documents_every_api_route():
    """README's API tables must cover the real route set: a new endpoint
    that lands without a row fails here. Alias prefixes (/api/antwan/*,
    /api/agent/*) collapse onto their canonical /api/oris/* paths, and
    path parameters are normalized (README writes {id}, routes {job_id})."""
    import os
    import re
    import sys

    sys.path.insert(0, str(ROOT / "backend"))
    os.environ.setdefault("WANGP_MODE", "live")
    os.environ.setdefault("DATA_DIR", str(ROOT / "data" / "test"))
    from app.main import app

    def norm(p: str) -> str:
        return re.sub(r"\{[^}]+\}", "{}", p)

    readme = norm((ROOT / "README.md").read_text(encoding="utf-8"))
    missing = []
    seen = set()
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/api/"):
            continue
        for alias in ("/api/antwan", "/api/agent"):
            if path.startswith(alias + "/"):
                path = "/api/oris" + path[len(alias) :]
                break
        path = norm(path)
        if path in seen:
            continue
        seen.add(path)
        if path not in readme:
            missing.append(path)
    assert not missing, f"routes missing from README API tables: {sorted(missing)}"


def test_no_local_planner_references_remain():
    # Oris is model-only (the OrisModel wrapper): no surface may promise a
    # built-in/local fallback planner again. tests/ is excluded: this guard
    # must name the phrases it bans.
    banned = ("local planner", "local rules", "built-in planner", "built-in local")
    scan_roots = [
        ROOT / "backend" / "app",
        ROOT / "frontend" / "src",
        ROOT / "docs",
        ROOT / "tools",
        ROOT / "colab",
        ROOT / "deploy",
        ROOT / ".github",
    ]
    files = [ROOT / "README.md", ROOT / ".env.example", ROOT / "run.sh"]
    for base in scan_roots:
        files.extend(p for p in base.rglob("*") if p.is_file())
    for path in files:
        if "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        for phrase in banned:
            assert phrase not in text, f"{phrase!r} remains in {path.relative_to(ROOT)}"


def test_no_deepy_references_remain():
    # Deepy (shim module, /api/deepy/* aliases, docs framing, env names) was
    # removed entirely — Oris is the agent. Keep the name out of the product
    # surface. tests/ itself is excluded: this guard must name the term it bans.
    scan_roots = [
        ROOT / "backend" / "app",
        ROOT / "frontend" / "src",
        ROOT / "docs",
        ROOT / "tools",
        ROOT / "colab",
        ROOT / "deploy",
        ROOT / ".github",
    ]
    files = [ROOT / "README.md", ROOT / ".env.example", ROOT / "run.sh"]
    for base in scan_roots:
        files.extend(p for p in base.rglob("*") if p.is_file())
    for path in files:
        if "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        assert (
            "deepy" not in text.lower()
        ), f"deepy reference remains in {path.relative_to(ROOT)}"


def test_quick_start_links_point_at_the_released_branch():
    """A pinned agent branch in the quick start sends users to a stale build.

    The README, both UI buttons and the notebook's own clone/checkout all used
    to hardcode `arena/133b792d-wangp`; `main` is the released studio (it has
    the Tailscale + tela work), so every one of them must say so.
    """
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "blob/main/colab/WanGP_Colab.ipynb" in readme
    assert "blob/arena/" not in readme and "arena/133b792d" not in readme

    constants = (ROOT / "frontend" / "src" / "constants.ts").read_text(encoding="utf-8")
    assert 'GITHUB_BRANCH = "main"' in constants
    for view in ("CreateView.tsx", "SetupView.tsx"):
        text = (ROOT / "frontend" / "src" / "components" / view).read_text(
            encoding="utf-8"
        )
        assert "COLAB_NOTEBOOK_URL" in text, f"{view} must use the shared constant"
        assert "arena/133b792d" not in text

    notebook = (ROOT / "colab" / "notebook_src.py").read_text(encoding="utf-8")
    assert 'ANTWAN_BRANCH = "main"' in notebook
