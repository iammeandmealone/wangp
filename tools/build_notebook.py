#!/usr/bin/env python3
"""Build colab/WanGP_Colab.ipynb from colab/notebook_src.py (percent format).

The .py file is the single source of truth for the Colab notebook: edit
cells there (``# %%`` = code, ``# %% [markdown]`` = markdown), then run:

    python tools/build_notebook.py          # regenerate the .ipynb
    python tools/build_notebook.py --check  # exit 1 if the .ipynb has drifted

CI runs the check via tests/test_notebook_source.py, so a hand-edited or
stale .ipynb fails loudly instead of silently rotting. Full headless
execution still needs a GPU runtime (cells install WanGP, open a
Tailscale Funnel and start servers) — use colab/colab_runner.py for that;
this tool guarantees the notebook *source* is always consistent.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "colab" / "notebook_src.py"
NB_PATH = ROOT / "colab" / "WanGP_Colab.ipynb"

METADATA = {
    "accelerator": "GPU",
    "colab": {"provenance": []},
    "kernelspec": {"display_name": "Python 3", "name": "python3"},
    "language_info": {"name": "python"},
}


def parse_src(text: str) -> list[tuple[str, str]]:
    """Parse percent-format source into [(cell_type, body_text), ...].

    Lines before the first marker must be blank or comments (the file
    header). Markdown bodies are comment-prefixed in the source and
    un-prefixed here. Trailing blank lines of each cell are normalized away.
    """
    cells: list[tuple[str, list[str]]] = []
    cur_type: str | None = None
    cur: list[str] = []
    for line in text.splitlines():
        if line.startswith("# %%"):
            if cur_type is not None:
                cells.append((cur_type, cur))
            cur_type = "markdown" if "[markdown]" in line else "code"
            cur = []
        elif cur_type is None:
            if line.strip() and not line.lstrip().startswith("#"):
                raise ValueError(
                    "content before the first cell marker must be comments only: "
                    f"{line!r}")
        elif cur_type == "markdown":
            if line.startswith("# "):
                cur.append(line[2:])
            elif line.startswith("#"):
                cur.append(line[1:])
            else:
                cur.append(line)
        else:
            cur.append(line)
    if cur_type is not None:
        cells.append((cur_type, cur))

    parsed: list[tuple[str, str]] = []
    for cell_type, lines in cells:
        while lines and lines[-1] == "":
            lines.pop()
        while lines and lines[0] == "":
            lines.pop(0)
        parsed.append((cell_type, "\n".join(lines)))
    return parsed


def _source_lines(body: str) -> list[str]:
    if not body:
        return []
    lines = body.split("\n")
    return [line + "\n" for line in lines[:-1]] + [lines[-1]]


def build_notebook(src_text: str) -> dict:
    cells = []
    for cell_type, body in parse_src(src_text):
        if cell_type == "markdown":
            cells.append({"cell_type": "markdown", "metadata": {},
                          "source": _source_lines(body)})
        else:
            cells.append({"cell_type": "code", "execution_count": None,
                          "metadata": {}, "outputs": [],
                          "source": _source_lines(body)})
    return {"cells": cells, "metadata": METADATA, "nbformat": 4, "nbformat_minor": 0}


def canonical(nb: dict) -> str:
    """Drift comparison key: cell types + sources + notebook metadata,
    ignoring JSON formatting/key order (those are the generator's choice)."""
    return json.dumps({
        "cells": [{"type": c.get("cell_type"),
                   "source": "".join(c.get("source", [])).rstrip("\n")}
                  for c in nb.get("cells", [])],
        "metadata": nb.get("metadata"),
        "nbformat": nb.get("nbformat"),
        "nbformat_minor": nb.get("nbformat_minor"),
    }, sort_keys=True)


def main(argv: list[str]) -> int:
    generated = build_notebook(SRC.read_text(encoding="utf-8"))
    if "--check" in argv:
        committed = json.loads(NB_PATH.read_text(encoding="utf-8"))
        if canonical(committed) != canonical(generated):
            print("ERROR: colab/WanGP_Colab.ipynb has drifted from colab/notebook_src.py.",
                  file=sys.stderr)
            print("Edit notebook_src.py and run: python tools/build_notebook.py", file=sys.stderr)
            return 1
        print("OK: WanGP_Colab.ipynb matches notebook_src.py")
        return 0
    text = json.dumps(generated, indent=1, ensure_ascii=False) + "\n"
    NB_PATH.write_text(text, encoding="utf-8")
    print(f"Wrote {NB_PATH} ({len(generated['cells'])} cells) from {SRC}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
