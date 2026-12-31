"""Server-side pipeline-bundle install — the backend half of the Setup
"Install pipeline bundle" button (tools/build_pipeline_bundle.py builds
the zip; tools/install_pipeline_bundle.py installs it on a bare machine).

One install, broken into steps:
1. download the bundle zip (URL from the request, else the server-wide
   PIPELINE_BUNDLE_URL env) with a hard size cap, streaming to a .part file;
2. verify every embedded file against the zip's manifest.json (size +
   sha256 of the zip *members*, before anything is extracted);
3. safely extract into DATA_DIR/pipeline-bundle/ (replacing the previous
   install — only that managed dir is ever removed, traversal entries are
   rejected);
4. fetch manifest "external" artifacts (e.g. WanGP when not embedded),
   checksum-verified when the manifest carries a hash.

Single-flight: one install runs at a time on a daemon thread; status is
observable via get_status() (GET /api/pipeline-bundle/status) so the UI
can poll. Dependency installation deliberately stays the one printed
consolidated command (`python3 install_pipeline.py` in the extracted
bundle, from the bundled standalone installer) — the server never pip-
installs pipeline deps into its own environment behind the user's back.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import config

MAX_BUNDLE_BYTES = 2 * 1024**3  # 2 GiB hard cap on any single download

_lock = threading.RLock()
_state: dict = {
    "state": "idle",
    "message": "",
    "result": None,
    "started_at": None,
    "finished_at": None,
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _set(**kw) -> None:
    with _lock:
        _state.update(kw)


def get_status() -> dict:
    with _lock:
        out = dict(_state)
        if isinstance(out.get("result"), dict):
            out["result"] = dict(out["result"])
        return out


def reset_state() -> None:
    """Back to idle (tests / a stuck-state recovery path)."""
    with _lock:
        _state.update(
            {
                "state": "idle",
                "message": "",
                "result": None,
                "started_at": None,
                "finished_at": None,
            }
        )


def _bundle_root() -> Path:
    return Path(config.DATA_DIR) / "pipeline-bundle"


def _bundle_zip() -> Path:
    return Path(config.DATA_DIR) / "pipeline-bundle.zip"


def _download(url: str, dest: Path) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    total = 0
    with urllib.request.urlopen(url, timeout=60) as resp, open(part, "wb") as out:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_BUNDLE_BYTES:
                part.unlink(missing_ok=True)
                raise RuntimeError(
                    f"download exceeds the {MAX_BUNDLE_BYTES // 1024 ** 3} GiB "
                    "bundle cap — refusing to continue."
                )
            out.write(chunk)
            if total % (64 * 1024 * 1024) < 1024 * 1024:
                _set(message=f"Downloading… {total // 1024 ** 2} MiB")
    part.replace(dest)
    return total


def _verify_zip(zip_path: Path) -> dict:
    """Verify manifest.json inside the zip against its members; return it."""
    problems: list[str] = []
    with zipfile.ZipFile(zip_path) as zf:
        infos = {info.filename: info for info in zf.infolist()}
        if "manifest.json" not in infos:
            raise RuntimeError(
                "bundle zip has no manifest.json — not a wangp "
                "pipeline bundle (see tools/build_pipeline_bundle.py)."
            )
        manifest = json.loads(zf.read("manifest.json"))
        for entry in manifest.get("files", []):
            rel = entry.get("path", "")
            if rel not in infos:
                problems.append(f"missing in zip: {rel}")
                continue
            if entry.get("size") is not None and infos[rel].file_size != entry["size"]:
                problems.append(f"size mismatch: {rel}")
                continue
            expected = entry.get("sha256")
            if expected:
                digest = hashlib.sha256()
                with zf.open(rel) as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest() != expected:
                    problems.append(f"sha256 mismatch: {rel}")
    if problems:
        shown = "; ".join(problems[:5])
        more = f" (+{len(problems) - 5} more)" if len(problems) > 5 else ""
        raise RuntimeError(f"bundle verification failed: {shown}{more}")
    return manifest


def _extract_all(zip_path: Path, root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    resolved = root.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            target = (root / name).resolve()
            if target != resolved and resolved not in target.parents:
                raise RuntimeError(f"unsafe zip entry outside target dir: {name}")
            if name.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def _extract_bundle(zip_path: Path, bundle_root: Path) -> None:
    data_dir = Path(config.DATA_DIR).resolve()
    if (
        bundle_root.resolve().parent != data_dir
        or bundle_root.name != "pipeline-bundle"
    ):
        raise RuntimeError(
            "refusing to replace anything outside " "DATA_DIR/pipeline-bundle."
        )
    if bundle_root.exists():
        shutil.rmtree(bundle_root)
    _extract_all(zip_path, bundle_root)


def _extract_single_top(zip_path: Path, dest_dir: Path) -> None:
    if dest_dir.exists() and any(dest_dir.iterdir()):
        raise RuntimeError(f"{dest_dir} already exists and is not empty.")
    dest_dir.mkdir(parents=True, exist_ok=True)
    staging = dest_dir.parent / (dest_dir.name + ".extract-tmp")
    if staging.exists():
        shutil.rmtree(staging)
    try:
        _extract_all(zip_path, staging)
        tops = [p for p in staging.iterdir()]
        src_root = tops[0] if len(tops) == 1 and tops[0].is_dir() else staging
        for child in src_root.iterdir():
            shutil.move(str(child), str(dest_dir / child.name))
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def _fetch_externals(bundle_root: Path, manifest: dict) -> list[str]:
    fetched: list[str] = []
    for ext in manifest.get("external", []):
        name = ext.get("name", "?")
        extract_to = ext.get("extract_to")
        target_dir = bundle_root / extract_to if extract_to else None
        if target_dir is not None and target_dir.is_dir() and any(target_dir.iterdir()):
            continue  # already extracted (e.g. embedded) — nothing to fetch
        dest = bundle_root / ext["dest"]
        _set(message=f"Downloading {name}…")
        _download(ext["url"], dest)
        expected = ext.get("sha256")
        if expected and _sha256_file(dest) != expected:
            dest.unlink(missing_ok=True)
            raise RuntimeError(f"{name}: sha256 mismatch after download — aborted.")
        if target_dir is not None:
            _set(message=f"Extracting {name}…")
            _extract_single_top(dest, target_dir)
            fetched.append(name)
    return fetched


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _install_body(url: str | None) -> None:
    """Worker: assumes _begin() has already marked the state running."""
    try:
        effective = (url or "").strip() or (
            getattr(config, "PIPELINE_BUNDLE_URL", "") or ""
        ).strip()
        if not effective:
            raise RuntimeError(
                "No bundle URL given and PIPELINE_BUNDLE_URL is not set on "
                "the server — paste a bundle zip URL in Setup or set the env var."
            )
        _set(message="Downloading pipeline bundle…")
        bundle_zip = _bundle_zip()
        _download(effective, bundle_zip)
        _set(message="Verifying pipeline bundle…")
        manifest = _verify_zip(bundle_zip)
        _set(message="Extracting pipeline bundle…")
        root = _bundle_root()
        _extract_bundle(bundle_zip, root)
        fetched = _fetch_externals(root, manifest)
        wan = root / "WanGP"
        result = {
            "bundle_dir": str(root),
            "wangp_root": str(wan) if wan.is_dir() else None,
            "files": len(manifest.get("files", [])),
            "external_fetched": fetched,
            "version": manifest.get("version"),
            "install_command": f"python3 {root / 'install_pipeline.py'}",
        }
        _set(
            state="succeeded",
            message="Pipeline bundle installed.",
            result=result,
            finished_at=_now(),
        )
    except Exception as exc:  # surfaced via status; the thread must not die loud
        _set(state="failed", message=str(exc), result=None, finished_at=_now())


def _begin() -> bool:
    with _lock:
        if _state["state"] == "running":
            return False
        _state.update(
            {
                "state": "running",
                "message": "Starting…",
                "result": None,
                "started_at": _now(),
                "finished_at": None,
            }
        )
        return True


def run_install(url: str | None = None) -> dict:
    """Synchronous install (tests/direct callers). Returns final status."""
    if not _begin():
        return get_status()
    _install_body(url)
    return get_status()


def start_install(url: str | None = None) -> dict:
    """Start the single-flight background install; returns current status.
    A second call while running returns the running status unchanged."""
    if not _begin():
        return get_status()
    threading.Thread(
        target=_install_body, args=(url,), daemon=True, name="pipeline-bundle-install"
    ).start()
    return get_status()
