"""Build the single-download pipeline bundle.

One zip containing everything the GPU pipeline needs to load:

    manifest.json          hashes/sizes for every embedded file + externals
    install_pipeline.py    standalone installer (verify -> fetch -> venv)
    README-BUNDLE.md       run book for the extracted bundle
    requirements-bridge.txt  bridge deps, pinned from backend/constraints.txt
    colab/                 colab_runner.py + wangp_colab_bridge.py + notebook
    WanGP/                 a full WanGP checkout, when --wangp-root is given
    weights/               model files, when --include-weights-from is given

Without --wangp-root, WanGP is recorded in the manifest as one external
download (the upstream codeload zip, optionally pinned with --wangp-ref)
that install_pipeline.py fetches and extracts on the target machine.
Model weights are embedded only when explicitly pointed at with
--include-weights-from (they are tens of GB; never silently bundled).
Anything else the pipeline fetches at runtime (tela binary/weights via
`colab_runner.py --tela --tela-pull`, WanGP's own model manager) is
documented in the bundle README instead of being faked into the zip.

Usage:
    python tools/build_pipeline_bundle.py --wangp-root ../WanGP
    python tools/build_pipeline_bundle.py            # WanGP fetched at install
    python tools/build_pipeline_bundle.py --force    # overwrite existing zip

Output defaults to dist/wangp-pipeline-bundle.zip (gitignored). Release
workflow builds the same artifact with the upstream checkout embedded.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WAN_GIT_URL = "https://github.com/deepbeepmeep/WanGP"
COLAB_FILES = [
    "colab/colab_runner.py",
    "colab/wangp_colab_bridge.py",
    "colab/WanGP_Colab.ipynb",
    "colab/notebook_src.py",
]
BRIDGE_DEPS = ("fastapi", "uvicorn", "python-multipart")
_SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules", "dist", "build"}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _iter_tree(root: Path):
    """Yield files under root (sorted, deterministic), skipping VCS/caches."""
    # NOTE: do not sorted() the walk itself — it would materialize the whole
    # tree before dirnames pruning can skip .git/__pycache__/.venv.
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in _SKIP_DIRS and not d.endswith(".egg-info")
        )
        for name in sorted(filenames):
            if name.endswith(".pyc"):
                continue
            yield Path(dirpath) / name


def _bridge_requirements() -> str:
    """Bridge dependency lines from backend/requirements.txt, pinned to backend/constraints.txt."""
    picked = []
    backend_reqs = REPO / "backend" / "requirements.txt"
    if backend_reqs.exists():
        for line in backend_reqs.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            for dep in BRIDGE_DEPS:
                head = (
                    stripped.split("[")[0]
                    .split("<")[0]
                    .split(">")[0]
                    .split("=")[0]
                    .split("~")[0]
                    .split("!")[0]
                    .strip()
                    .lower()
                )
                if head == dep:
                    picked.append(stripped)
    defaults = {
        "fastapi": "fastapi>=0.110",
        "uvicorn": "uvicorn[standard]>=0.29",
        "python-multipart": "python-multipart>=0.0.9",
    }
    have = {
        p.split("[")[0]
        .split("<")[0]
        .split(">")[0]
        .split("=")[0]
        .split("~")[0]
        .split("!")[0]
        .strip()
        .lower()
        for p in picked
    }
    for dep in BRIDGE_DEPS:
        if dep not in have:
            picked.append(defaults[dep])
    pins = _constraint_pins()
    pinned = []
    for line in picked:
        name = _req_head(line)
        if name not in pins:
            pinned.append(line)  # no pin: keep the range rather than drop the dep
            continue
        extras = line[line.index("[") : line.index("]") + 1] if "[" in line else ""
        for version, marker in pins[name]:
            pinned.append(f"{name}{extras}=={version}" + (f"; {marker}" if marker else ""))
    return "\n".join(pinned) + "\n"


def _req_head(line: str) -> str:
    """Bare lowercase distribution name of a requirement line."""
    return (
        line.split("[")[0]
        .split("<")[0]
        .split(">")[0]
        .split("=")[0]
        .split("~")[0]
        .split("!")[0]
        .split(";")[0]
        .strip()
        .lower()
    )


def _constraint_pins() -> dict:
    """{name: [(version, marker_or_empty), ...]} from backend/constraints.txt."""
    pins: dict = {}
    path = REPO / "backend" / "constraints.txt"
    if not path.exists():
        return pins
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "==" not in line:
            continue
        spec, _, marker = line.partition(";")
        name, _, version = spec.partition("==")
        pins.setdefault(name.strip().lower(), []).append((version.strip(), marker.strip()))
    return pins


def _human(size: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"


def _bundle_readme(
    *,
    version: str,
    wangp_embedded: bool,
    wangp_ref: str,
    weights: list[tuple[str, int]],
) -> str:
    lines = [
        "# wangp pipeline bundle",
        "",
        f"Version: `{version}` — one download containing the GPU pipeline side "
        "of Antwan (bridge + runner + WanGP + pinned deps"
        + (", weights" if weights else "")
        + ").",
        "",
        "## Install (one command)",
        "",
        "```bash",
        "python3 install_pipeline.py            # verify, fetch externals, venv",
        "python3 install_pipeline.py --dry-run  # verify + show plan only",
        "```",
        "",
        "This verifies every embedded file against `manifest.json`, downloads "
        "anything recorded as external, and pip-installs the requirements "
        "into `pipeline-venv/`. Safe to re-run.",
        "",
        "## WanGP checkout",
        "",
    ]
    if wangp_embedded:
        lines.append("Embedded in this bundle under `WanGP/` (verified by hash).")
    else:
        lines += [
            "Not embedded at build time: the installer downloads it once from",
            f"`https://codeload.github.com/deepbeepmeep/WanGP/zip/refs/heads/{wangp_ref}` "
            "and extracts it to `WanGP/`.",
        ]
    lines += ["", "## Model weights", ""]
    if weights:
        lines.append("Embedded under `weights/` at build time:")
        lines += [f"- `{name}` ({_human(size)})" for name, size in weights]
        lines += [
            "",
            "Point the pipeline at them, e.g. for tela:",
            "`TELA_CHECKPOINT_FL2VA=<abs path>` / `TELA_CHECKPOINT_REF2VA=<abs path>`",
            "(see docs/TELA.md in the studio repo), or copy them into WanGP's "
            "models folder for cli mode.",
        ]
    else:
        lines += [
            "Not embedded (tens of GB by design). Fetch once after install, per mode:",
            "- WanGP cli/colab models: WanGP's own model manager / first-run downloads.",
            "- tela: `pipeline-venv/bin/python colab/colab_runner.py --detach --tela --tela-pull` "
            "(supported GPUs sm_86/sm_89/sm_120).",
        ]
    lines += [
        "",
        "## Run",
        "",
        "On a Colab/GPU machine (bridge + Tailscale Funnel tunnel):",
        "",
        "```bash",
        "pipeline-venv/bin/python colab/colab_runner.py --detach",
        "# ^ honors TAILSCALE_AUTHKEY / BRIDGE_TOKEN from env or Colab Secrets;",
        "#   add --tela --tela-pull for the low-VRAM tela engine (supported GPUs)",
        "```",
        "",
        "Then copy the READY box into Antwan Setup → Credentials (mode colab).",
        "",
        "Locally with Antwan in cli mode: point `WANGP_ROOT` at this bundle's "
        "`WanGP/` folder (Antwan itself is the separate studio repo/release zip).",
        "",
        "## Verify anytime",
        "",
        "`python3 install_pipeline.py --dry-run` re-checks all hashes and "
        "reports the install plan without changing anything.",
        "",
    ]
    return "\n".join(lines) + "\n"


def _git_version() -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    return "dev"


def build_bundle(
    out: Path,
    wangp_root: Path | None = None,
    wangp_ref: str = "main",
    weights_dirs=(),
    version: str | None = None,
    force: bool = False,
) -> dict:
    out = Path(out)
    if out.exists() and not force:
        raise FileExistsError(f"{out} already exists — pass --force to overwrite.")
    version = version or _git_version()

    # (arcname, kind, payload): kind "file" -> Path on disk, "text" -> str
    entries: list[tuple[str, str, object]] = []
    for rel in COLAB_FILES:
        src = REPO / rel
        if not src.exists():
            raise FileNotFoundError(f"expected repo file missing: {rel}")
        entries.append((rel, "file", src))
    installer_src = REPO / "tools" / "install_pipeline_bundle.py"
    entries.append(("install_pipeline.py", "file", installer_src))
    entries.append(("requirements-bridge.txt", "text", _bridge_requirements()))

    weights_meta: list[tuple[str, int]] = []
    if wangp_root:
        wangp_root = Path(wangp_root)
        if not (wangp_root / "wgp.py").exists():
            raise FileNotFoundError(
                f"--wangp-root {wangp_root} has no wgp.py — "
                "point it at a WanGP checkout."
            )
        for path in _iter_tree(wangp_root):
            entries.append(
                (f"WanGP/{path.relative_to(wangp_root).as_posix()}", "file", path)
            )
    for weights_dir in weights_dirs:
        weights_dir = Path(weights_dir)
        if not weights_dir.is_dir():
            raise FileNotFoundError(
                f"--include-weights-from {weights_dir} is not a directory."
            )
        for path in _iter_tree(weights_dir):
            arc = (
                f"weights/{weights_dir.name}/{path.relative_to(weights_dir).as_posix()}"
            )
            entries.append((arc, "file", path))
            weights_meta.append((arc, path.stat().st_size))

    arcs = [arc for arc, _kind, _payload in entries]
    if len(arcs) != len(set(arcs)):
        dupes = sorted({a for a in arcs if arcs.count(a) > 1})
        raise ValueError(f"duplicate bundle paths (overlapping inputs?): {dupes[:5]}")

    readme = _bundle_readme(
        version=version,
        wangp_embedded=bool(wangp_root),
        wangp_ref=wangp_ref,
        weights=sorted(weights_meta),
    )
    entries.append(("README-BUNDLE.md", "text", readme))
    entries.sort(key=lambda e: e[0])

    files_meta = []
    for arc, kind, payload in entries:
        if kind == "file":
            data_path = Path(payload)
            files_meta.append(
                {
                    "path": arc,
                    "sha256": _sha256_file(data_path),
                    "size": data_path.stat().st_size,
                }
            )
        else:
            data = str(payload).encode("utf-8")
            files_meta.append(
                {"path": arc, "sha256": _sha256_bytes(data), "size": len(data)}
            )

    external = []
    if not wangp_root:
        external.append(
            {
                "name": "WanGP",
                "url": f"https://codeload.github.com/deepbeepmeep/WanGP/zip/refs/heads/{wangp_ref}",
                "dest": "WanGP.zip",
                "extract_to": "WanGP",
                "sha256": None,  # upstream archive rebuilt per ref; recorded honestly
            }
        )
    pip_requirements = ["requirements-bridge.txt"]
    if wangp_root and (Path(wangp_root) / "requirements.txt").exists():
        pip_requirements.append("WanGP/requirements.txt")
    notes = [
        "tela binary/weights are fetched by `colab_runner.py --tela "
        "[--tela-pull]` (supported GPUs sm_86/sm_89/sm_120), not embedded."
    ]
    if weights_meta:
        notes.append(
            f"{len(weights_meta)} weight file(s) embedded under weights/ — "
            "point TELA_CHECKPOINT_* / WanGP models at them (see README-BUNDLE.md)."
        )
    else:
        notes.append(
            "Model weights are not embedded (tens of GB) — fetch once via "
            "WanGP's model manager or `tela pull` after install."
        )

    manifest = {
        "name": "wangp-pipeline-bundle",
        "version": version,
        "wangp": {
            "embedded": bool(wangp_root),
            "ref": None if wangp_root else wangp_ref,
            "source": WAN_GIT_URL,
        },
        "files": files_meta,
        "external": external,
        "pip_requirements": pip_requirements,
        "entrypoints": {
            "colab_runner": "colab/colab_runner.py",
            "bridge": "colab/wangp_colab_bridge.py",
            "installer": "install_pipeline.py",
        },
        "notes": notes,
    }
    manifest_text = json.dumps(manifest, indent=2, sort_keys=True) + "\n"

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    with zipfile.ZipFile(
        tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as zf:
        for arc, kind, payload in entries:
            if kind == "file":
                zf.write(payload, arc)
            else:
                zf.writestr(arc, payload)
        zf.writestr("manifest.json", manifest_text)
    tmp.replace(out)
    return {
        "out": str(out),
        "size": out.stat().st_size,
        "version": version,
        "files": len(files_meta),
        "external": [e["name"] for e in external],
        "weights": len(weights_meta),
        "manifest": manifest,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Build the single-download wangp pipeline bundle"
    )
    ap.add_argument(
        "--out",
        default=str(REPO / "dist" / "wangp-pipeline-bundle.zip"),
        help="output zip path (default: dist/wangp-pipeline-bundle.zip)",
    )
    ap.add_argument(
        "--wangp-root",
        default=None,
        help="embed this WanGP checkout (folder containing wgp.py); "
        "omit to record WanGP as a one-time external download",
    )
    ap.add_argument(
        "--wangp-ref",
        default="main",
        help="upstream ref for the external WanGP download (default: main)",
    )
    ap.add_argument(
        "--include-weights-from",
        action="append",
        default=[],
        metavar="DIR",
        help="embed model files from DIR under weights/<DIR name>/ (repeatable)",
    )
    ap.add_argument(
        "--version", default=None, help="bundle version label (default: git short sha)"
    )
    ap.add_argument(
        "--force", action="store_true", help="overwrite an existing output zip"
    )
    args = ap.parse_args(argv)
    try:
        summary = build_bundle(
            Path(args.out),
            wangp_root=Path(args.wangp_root) if args.wangp_root else None,
            wangp_ref=args.wangp_ref,
            weights_dirs=args.include_weights_from,
            version=args.version,
            force=args.force,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(
        f"Bundle built: {summary['out']} ({_human(summary['size'])}, version {summary['version']})"
    )
    print(
        f"  embedded files: {summary['files']}; weights embedded: {summary['weights']}"
    )
    print(
        "  WanGP: "
        + (
            f"external download at install ({', '.join(summary['external'])})"
            if summary["external"]
            else "embedded in the zip"
        )
    )
    print("Install on the target machine: unzip, then `python3 install_pipeline.py`.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
