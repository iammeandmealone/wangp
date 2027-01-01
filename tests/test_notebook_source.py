"""The Colab notebook is code: colab/notebook_src.py (percent format) is
the source of truth, tools/build_notebook.py generates the .ipynb, and
this test fails CI on any drift between them. Full headless execution
still needs a GPU runtime (see docs/AUTOMATION.md); consistency and
parseability are what CI can guarantee."""

import ast
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "colab" / "notebook_src.py"
NB = ROOT / "colab" / "WanGP_Colab.ipynb"


def _load_builder():
    spec = importlib.util.spec_from_file_location(
        "build_notebook", ROOT / "tools" / "build_notebook.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def builder():
    return _load_builder()


@pytest.fixture(scope="module")
def generated(builder):
    return builder.build_notebook(SRC.read_text(encoding="utf-8"))


def test_notebook_matches_its_source(builder, generated):
    import json

    committed = json.loads(NB.read_text(encoding="utf-8"))
    assert (
        builder.canonical(committed) == builder.canonical(generated)
    ), "WanGP_Colab.ipynb drifted from notebook_src.py — run: python tools/build_notebook.py"


def _ipython_to_python(src: str) -> str:
    """Neutralize IPython syntax for ast.parse: Colab cells may use cell
    magics (e.g. cell 3's %%writefile) and line magics/shell escapes,
    which are valid in Jupyter but not in ast. Magic/shell lines become
    comments/pass; everything else is byte-identical. (A %/! line inside
    a multiline string at column 0 would be mangled — none exist today;
    this is a parse smoke check, not execution.)"""
    out = []
    for line in src.splitlines():
        if line.startswith("%%"):
            out.append("# [cell magic removed for parse check] " + line)
        elif line.startswith(("%", "!")):
            out.append("pass  # [ipython line removed for parse check]")
        else:
            out.append(line)
    return "\n".join(out)


def test_every_code_cell_parses(generated):
    code_cells = [c for c in generated["cells"] if c["cell_type"] == "code"]
    assert len(code_cells) >= 8
    for i, cell in enumerate(code_cells):
        src = _ipython_to_python("".join(cell["source"]))
        try:
            ast.parse(src)  # every cell is valid Python (modulo IPython syntax)
        except SyntaxError as exc:
            raise AssertionError(f"code cell {i} does not parse: {exc}") from exc


def test_percent_markers_match_cell_count(generated):
    markers = [
        ln
        for ln in SRC.read_text(encoding="utf-8").splitlines()
        if ln.startswith("# %%")
    ]
    assert len(markers) == len(generated["cells"]) == 13  # +3: bridge/gate headings, gate cell


def test_builder_check_mode_passes():
    r = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "build_notebook.py"), "--check"],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )
    assert r.returncode == 0, r.stderr + r.stdout


def test_parse_src_rejects_code_before_first_marker(builder):
    with pytest.raises(ValueError, match="before the first cell marker"):
        builder.parse_src("x = 1\n# %%\ny = 2\n")
    # comment header + one markdown + one code cell round-trips
    cells = builder.parse_src(
        "# header\n\n# %% [markdown]\n# Title\n#\n# body\n\n# %%\nprint(1)\n"
    )
    assert cells == [("markdown", "Title\n\nbody"), ("code", "print(1)")]


def test_notebook_embedded_bridge_matches_repo_file():
    """Notebook cell 3 embeds a %%writefile copy of colab/wangp_colab_bridge.py;
    it must never silently drift from the real file Colab users would run
    via the runner (refresh: splice the file in, rebuild the notebook)."""
    src = (ROOT / "colab" / "notebook_src.py").read_text(encoding="utf-8")
    lines = src.splitlines(keepends=True)
    wf = next(
        i
        for i, line in enumerate(lines)
        if line.startswith("%%writefile /content/wangp_colab_bridge.py")
    )
    nxt = next(i for i in range(wf + 1, len(lines)) if lines[i].startswith("# %%"))
    embedded = "".join(lines[wf + 1 : nxt]).rstrip("\n")
    bridge = (
        (ROOT / "colab" / "wangp_colab_bridge.py")
        .read_text(encoding="utf-8")
        .rstrip("\n")
    )
    assert embedded == bridge


def test_notebook_embedded_ollama_gate_matches_repo_file():
    """Notebook cell 5b embeds a %%writefile copy of colab/ollama_gate.py: the
    public Ollama tunnel must never reach an ungated copy."""
    src = (ROOT / "colab" / "notebook_src.py").read_text(encoding="utf-8")
    lines = src.splitlines(keepends=True)
    wf = next(
        i
        for i, line in enumerate(lines)
        if line.startswith("%%writefile /content/ollama_gate.py")
    )
    nxt = next(i for i in range(wf + 1, len(lines)) if lines[i].startswith("# %%"))
    embedded = "".join(lines[wf + 1 : nxt]).rstrip("\n")
    gate = (ROOT / "colab" / "ollama_gate.py").read_text(encoding="utf-8").rstrip("\n")
    assert embedded == gate


def test_writefile_magic_is_first_line_of_its_cell():
    """IPython only treats %%writefile as a cell magic on the cell's first line;
    a heading comment above it turns it into a broken line magic."""
    lines = (ROOT / "colab" / "notebook_src.py").read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        if line.startswith("%%writefile"):
            assert lines[i - 1].startswith("# %%"), line  # the magic starts its cell
