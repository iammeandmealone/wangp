"""Server-side pipeline-bundle install — the backend half of the Setup
"Install pipeline bundle" button (tools/build_pipeline_bundle.py builds
the zip; tools/install_pipeline_bundle.py installs it on a bare machine).

One install, broken into steps:
1. check the URL (request, else the server-wide PIPELINE_BUNDLE_URL env):
   http(s) only, and a host that resolves to a private/loopback/link-local
   address — or a file:// URL — needs PIPELINE_BUNDLE_ALLOW_LOCAL=1. There is
   no way for a caller to make the server fetch an internal endpoint for them;
2. download the bundle zip with a hard size cap, streaming to a .part file;
3. verify every embedded file against the zip's manifest.json (size +
   sha256 of the zip *members*, before anything is extracted);
4. extract into a fresh DATA_DIR/pipeline-bundle.new (traversal entries are
   rejected), fetch manifest "external" artifacts there, checksum-verified
   when the manifest carries a hash, then swap the new tree into place — a
   failed download or a bad checksum leaves the working install untouched.

Single-flight: one install runs at a time on a daemon thread; status is
observable via get_status() (GET /api/pipeline-bundle/status) so the UI
can poll. Dependency installation deliberately stays the one printed
consolidated command (`python3 install_pipeline.py` in the extracted
bundle, from the bundled standalone installer) — the server never pip-
installs pipeline deps into its own environment behind the user's back.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import shutil
import socket
import threading
import urllib.parse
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


def sweep_leftovers() -> int:
    """Remove staging/backup trees and partial downloads from a killed run.

    Only the managed names next to DATA_DIR/pipeline-bundle are touched, so a
    crash mid-install cannot slowly fill the disk with 2 GiB .part files.
    """
    removed = 0
    root = _bundle_root()
    for path in (_staging_root(root), root.parent / (root.name + ".old")):
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    part = _bundle_zip().with_name(_bundle_zip().name + ".part")
    if part.exists():
        part.unlink(missing_ok=True)
        removed += 1
    return removed


_ALLOWED_SCHEMES = {"http", "https", "file"}


def _host_is_local(host: str) -> bool:
    """True when ``host`` is (or resolves to) a loopback/private/link-local/
    reserved address — the SSRF surface we refuse by default."""
    host = (host or "").strip().strip("[]").lower()
    if not host:
        return True  # no host at all: nothing sane to fetch
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return True
    candidates = []
    try:
        candidates.append(ipaddress.ip_address(host))
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None)
        except OSError as exc:
            raise RuntimeError(f"cannot resolve {host!r}: {exc}") from None
        for info in infos:
            addr = info[4][0]
            # strip an IPv6 scope id such as fe80::1%eth0
            addr = addr.split("%", 1)[0]
            try:
                candidates.append(ipaddress.ip_address(addr))
            except ValueError:  # pragma: no cover - getaddrinfo returned junk
                continue
    if not candidates:
        raise RuntimeError(f"cannot resolve {host!r}")
    for addr in candidates:
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        ):
            return True
    return False


def check_url(url: str, *, source: str = "request") -> str:
    """Refuse any URL the server must not fetch on a caller's behalf.

    ``source`` is "request" (a URL a client posted) or "config" (the
    operator-set PIPELINE_BUNDLE_URL / a manifest inside an already-verified
    bundle). Only ``config`` URLs may be local without the opt-in flag, so a
    request can never turn the studio into a proxy for internal services.
    """
    text = str(url or "").strip()
    if not text:
        raise RuntimeError("no bundle URL given")
    parsed = urllib.parse.urlsplit(text)
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise RuntimeError(
            f"unsupported bundle URL scheme {scheme or '(none)'!r} — use "
            "http(s):// (file:// needs PIPELINE_BUNDLE_ALLOW_LOCAL=1)"
        )
    if not getattr(config, "PIPELINE_BUNDLE_ALLOW_LOCAL", False):
        if scheme == "file":
            raise RuntimeError(
                "file:// bundle URLs are disabled: install from an http(s) URL, "
                "or set PIPELINE_BUNDLE_ALLOW_LOCAL=1 on a trusted machine."
            )
        if _host_is_local(parsed.hostname or ""):
            raise RuntimeError(
                f"refusing to fetch {parsed.hostname or 'the bundle host'!r}: it is a "
                "local/private address. Set PIPELINE_BUNDLE_ALLOW_LOCAL=1 to allow a "
                "LAN mirror."
            )
    return text


def _inside(root: Path, candidate: Path) -> Path:
    """Resolve ``candidate`` and require it to stay inside ``root``."""
    resolved_root = root.resolve()
    target = (root / candidate).resolve()
    if target != resolved_root and resolved_root not in target.parents:
        raise RuntimeError(f"refusing a bundle path outside {root}: {candidate}")
    return target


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


def _check_bundle_root(bundle_root: Path) -> None:
    data_dir = Path(config.DATA_DIR).resolve()
    if (
        bundle_root.resolve().parent != data_dir
        or bundle_root.name != "pipeline-bundle"
    ):
        raise RuntimeError(
            "refusing to replace anything outside " "DATA_DIR/pipeline-bundle."
        )


def _extract_bundle(zip_path: Path, bundle_root: Path) -> None:
    """Extract straight into ``bundle_root`` (callers that need rollback use
    the staging helpers in _install_body instead)."""
    _check_bundle_root(bundle_root)
    if bundle_root.exists():
        shutil.rmtree(bundle_root)
    _extract_all(zip_path, bundle_root)


def _staging_root(bundle_root: Path) -> Path:
    return bundle_root.parent / (bundle_root.name + ".new")


def _swap_in(staging: Path, bundle_root: Path) -> None:
    """Replace ``bundle_root`` with ``staging`` in two renames.

    The previous install is only removed after the new tree is in place, so a
    crash between the renames leaves either the old or the new tree — never a
    half-written one (the failure mode of extracting over the live install).
    """
    _check_bundle_root(bundle_root)
    backup = bundle_root.parent / (bundle_root.name + ".old")
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
    had_previous = bundle_root.exists()
    if had_previous:
        bundle_root.rename(backup)
    try:
        staging.rename(bundle_root)
    except Exception:
        if had_previous and backup.exists() and not bundle_root.exists():
            backup.rename(bundle_root)  # put the working install back
        raise
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)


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
        if not isinstance(ext, dict):
            raise RuntimeError("manifest external entries must be objects")
        name = ext.get("name", "?")
        # The manifest is inside the (verified) zip, but it is still remote
        # input: its paths must not escape the bundle dir and its URLs must
        # pass the same policy as the bundle URL itself.
        extract_to = ext.get("extract_to")
        target_dir = _inside(bundle_root, extract_to) if extract_to else None
        if target_dir is not None and target_dir.is_dir() and any(target_dir.iterdir()):
            continue  # already extracted (e.g. embedded) — nothing to fetch
        dest_rel = str(ext.get("dest") or "").strip()
        if not dest_rel:
            raise RuntimeError(f"{name}: manifest entry has no dest")
        dest = _inside(bundle_root, dest_rel)
        _set(message=f"Downloading {name}…")
        _download(check_url(str(ext.get("url") or ""), source="bundle"), dest)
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
        # A URL the client posted is "request" (no local access); the env
        # default is the operator's own choice and may point at a LAN mirror.
        from_request = bool((url or "").strip())
        effective = check_url(effective, source="request" if from_request else "config")
        _set(message="Downloading pipeline bundle…")
        bundle_zip = _bundle_zip()
        _download(effective, bundle_zip)
        _set(message="Verifying pipeline bundle…")
        manifest = _verify_zip(bundle_zip)
        _set(message="Extracting pipeline bundle…")
        root = _bundle_root()
        staging = _staging_root(root)
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        _extract_all(bundle_zip, staging)
        try:
            fetched = _fetch_externals(staging, manifest)
            _set(message="Installing pipeline bundle…")
            _swap_in(staging, root)
        except Exception:
            # Never leave a half-installed tree behind for the next run to
            # mistake for the real one.
            shutil.rmtree(staging, ignore_errors=True)
            raise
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
