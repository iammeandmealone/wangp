"""Install a wangp pipeline bundle — the single-download artifact built by
tools/build_pipeline_bundle.py.

Extract the zip anywhere, then run this (stdlib only, no repo checkout
needed):

    python3 install_pipeline.py            # verify + fetch externals + venv
    python3 install_pipeline.py --dry-run  # verify + show the plan only
    python3 install_pipeline.py --skip-deps --skip-external

What it does, in order:
1. Verifies every embedded file against manifest.json (sha256 + size).
   Any mismatch aborts with exit 2 before anything is downloaded/installed.
2. Fetches manifest["external"] artifacts (e.g. the WanGP source zip when
   it was not embedded at build time) into the bundle dir, verifying the
   sha256 when the manifest carries one, and extracts them safely.
3. Unless --skip-deps: creates pipeline-venv/ (or --venv PATH) and pip-
   installs manifest["pip_requirements"] into it.

Exit codes: 0 ok, 2 checksum/size mismatch, 1 other failure (message on
stderr). Re-running is safe: present+verified externals are skipped.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(bundle_dir: Path) -> dict:
    manifest_path = Path(bundle_dir) / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"no manifest.json in {bundle_dir} — extract the pipeline bundle "
            "zip first, then run install_pipeline.py from the extracted dir."
        )
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def verify_bundle(bundle_dir: Path, manifest: dict) -> list[str]:
    """Return a list of mismatch descriptions ([] = every file verified)."""
    problems = []
    for entry in manifest.get("files", []):
        rel = entry.get("path", "")
        target = Path(bundle_dir) / rel
        if not target.is_file():
            problems.append(f"missing: {rel}")
            continue
        size = entry.get("size")
        if size is not None and target.stat().st_size != size:
            problems.append(f"size mismatch: {rel}")
            continue
        expected = entry.get("sha256")
        if expected and _sha256(target) != expected:
            problems.append(f"sha256 mismatch: {rel}")
    return problems


def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    print(f"Downloading {url} -> {dest} ...")
    total = 0
    with urllib.request.urlopen(url, timeout=60) as resp, open(part, "wb") as out:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            total += len(chunk)
            if total % (16 * 1024 * 1024) < 1024 * 1024:
                print(f"  {total / (1024 * 1024):.0f} MiB downloaded ...")
    os.replace(part, dest)
    print(f"  downloaded {total / (1024 * 1024):.1f} MiB")


def _safe_extract(zip_path: Path, staging: Path) -> None:
    root = staging.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            target = (staging / name).resolve()
            if not str(target).startswith(str(root) + os.sep):
                raise RuntimeError(f"unsafe zip entry outside target dir: {name}")
            if name.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def _extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Extract a zip into dest_dir, stripping a single top-level wrapper
    folder when present (e.g. codeload's WanGP-main/ containing wgp.py)."""
    if dest_dir.exists() and any(dest_dir.iterdir()):
        raise RuntimeError(
            f"{dest_dir} already exists and is not empty — "
            "remove it or install into a fresh bundle dir."
        )
    dest_dir.mkdir(parents=True, exist_ok=True)
    staging = dest_dir.parent / (dest_dir.name + ".extract-tmp")
    if staging.exists():
        shutil.rmtree(staging)
    try:
        _safe_extract(zip_path, staging)
        tops = {p.name for p in staging.iterdir()}
        src_root = staging
        if len(tops) == 1:
            only = staging / next(iter(tops))
            if only.is_dir():
                src_root = only
        for child in src_root.iterdir():
            shutil.move(str(child), str(dest_dir / child.name))
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def _external_present(bundle_dir: Path, ext: dict) -> bool:
    extract_to = ext.get("extract_to")
    return (
        bool(extract_to)
        and (Path(bundle_dir) / extract_to).is_dir()
        and any((Path(bundle_dir) / extract_to).iterdir())
    )


def fetch_externals(bundle_dir: Path, manifest: dict) -> None:
    for ext in manifest.get("external", []):
        name = ext.get("name", "?")
        dest = Path(bundle_dir) / ext["dest"]
        if _external_present(bundle_dir, ext):
            print(
                f"{name}: already extracted at {ext['extract_to']} — skipping download."
            )
            continue
        expected = ext.get("sha256")
        if dest.is_file() and (not expected or _sha256(dest) == expected):
            print(f"{name}: {dest} already downloaded and verified — skipping.")
        else:
            if dest.is_file():
                print(f"{name}: {dest} failed checksum — re-downloading.")
            _download(ext["url"], dest)
            if expected and _sha256(dest) != expected:
                dest.unlink(missing_ok=True)
                raise RuntimeError(
                    f"{name}: sha256 mismatch after download — aborted, "
                    "file removed. Re-run to retry."
                )
            if not expected:
                print(
                    f"  WARNING: no sha256 in manifest for {name} — downloaded unverified."
                )
        if ext.get("extract_to"):
            print(f"{name}: extracting -> {ext['extract_to']} ...")
            _extract_zip(dest, Path(bundle_dir) / ext["extract_to"])


def _venv_python(venv_dir: Path) -> Path:
    candidate = Path(venv_dir) / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    return candidate


def install_deps(bundle_dir: Path, manifest: dict, venv_dir: Path) -> None:
    reqs = [Path(bundle_dir) / rel for rel in manifest.get("pip_requirements", [])]
    reqs = [r for r in reqs if r.is_file()]
    if not reqs:
        print("No pip requirements to install (manifest list empty or files missing).")
        return
    venv_dir = Path(venv_dir)
    if not _venv_python(venv_dir).exists():
        print(f"Creating venv at {venv_dir} ...")
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)
    venv_python = _venv_python(venv_dir)
    for req in reqs:
        print(f"Installing {req.name} into {venv_dir} ...")
        subprocess.run(
            [str(venv_python), "-m", "pip", "install", "-r", str(req)], check=True
        )
    print("Dependencies installed.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Install a wangp pipeline bundle (single download)"
    )
    ap.add_argument(
        "--bundle-dir",
        default=None,
        help="extracted bundle dir (default: this script's directory)",
    )
    ap.add_argument(
        "--venv",
        default=None,
        help="venv to create/use (default: <bundle>/pipeline-venv)",
    )
    ap.add_argument(
        "--skip-deps",
        action="store_true",
        help="verify + fetch externals only; skip venv/pip",
    )
    ap.add_argument(
        "--skip-external",
        action="store_true",
        help="verify (+ deps) only; skip downloads",
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="verify + print the plan; change nothing"
    )
    args = ap.parse_args(argv)

    bundle_dir = (
        Path(args.bundle_dir) if args.bundle_dir else Path(__file__).resolve().parent
    )
    venv_dir = Path(args.venv) if args.venv else bundle_dir / "pipeline-venv"
    try:
        manifest = load_manifest(bundle_dir)
        problems = verify_bundle(bundle_dir, manifest)
        if problems:
            for problem in problems:
                print(f"ERROR: {problem}", file=sys.stderr)
            print(
                "Bundle verification failed — re-extract a fresh copy of the zip.",
                file=sys.stderr,
            )
            return 2
        n_files = len(manifest.get("files", []))
        print(f"Verified {n_files} embedded file(s) in {bundle_dir}.")

        if args.dry_run:
            for ext in manifest.get("external", []):
                state = (
                    "already present"
                    if _external_present(bundle_dir, ext)
                    else "would download"
                )
                print(f"external {ext.get('name', '?')}: {state} <- {ext.get('url')}")
            if not args.skip_deps:
                print(
                    "deps: would create venv and pip-install: "
                    + ", ".join(manifest.get("pip_requirements", []) or ["(none)"])
                )
            print("Dry run OK — nothing downloaded or installed.")
            return 0

        if not args.skip_external:
            fetch_externals(bundle_dir, manifest)
        if not args.skip_deps:
            install_deps(bundle_dir, manifest, venv_dir)

        runner = manifest.get("entrypoints", {}).get(
            "colab_runner", "colab/colab_runner.py"
        )
        venv_python = _venv_python(venv_dir)
        print("\nPipeline bundle installed.")
        print(f"Run on a GPU/Colab machine:  {venv_python} {runner} --detach")
        print(
            "Or point Antwan (cli mode) WANGP_ROOT at the WanGP folder in this bundle."
        )
        for note in manifest.get("notes", []):
            print(f"Note: {note}")
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
