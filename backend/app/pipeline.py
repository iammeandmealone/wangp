"""Pipeline adapters — one interface, three backends (cli, api, colab).

Every adapter implements:
    run(job, input_paths, output_dir, progress_cb, is_cancelled) -> list[Path]

progress_cb(pct:int, stage:str) updates the website job row.
is_cancelled() -> bool lets the worker stop a run.

1) CliPipeline  — the documented headless path:
       python wgp.py --process settings.json --output-dir OUT
   We build the settings.json WanGP's "Export Settings" button produces,
   stream stdout, parse "[step/total]" progress, handle cancel/timeout.
2) ApiPipeline  — the documented in-process path:
       from shared.api import init
       session = init(root=WanGP_ROOT, output_dir=...)
       job = session.submit_task(settings, callbacks=...)
       result = job.result()   # result.success, result.generated_files
   Required when WanGP is *not* run as a subprocess (plugins, embedding).
3) ColabPipeline — GPU without owning one: submits the same WanGP settings
   (+ input files) over HTTP to a bridge running inside a Google Colab GPU
   runtime (colab/wangp_colab_bridge.py), polls progress there, and
   downloads the finished outputs. The runtime can be started by hand in
   the Colab UI notebook, via the official Colab CLI (`colab new --gpu T4`
   + `colab exec`), or provisioned via the official Colab API/MCP — the
   bridge protocol is the same either way; only WANGP_COLAB_URL/token differ.
"""
from __future__ import annotations

import json
import queue
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from pathlib import Path

from . import config

VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".gif"}
PROGRESS_RE = re.compile(r"\[(\d+)\s*/\s*(\d+)\]")


class PipelineError(RuntimeError):
    pass


class Cancelled(Exception):
    pass


def build_settings(job: dict, input_paths: list[Path]) -> dict:
    """Map website fields -> WanGP settings dict.

    Media keys per WanGP's official docs/SETTINGS.md (checked 2026-12-28):
      image_to_video : image_start (+ image_prompt_type "S"), image_end ("E")
      video_recreate : video_guide (+ video_prompt_type flags, e.g. "V" for a
                       control video; "+"=2nd guide video_guide2, "*"=3rd),
                       image_refs for reference images.
      NOTE: video_source is for *continuation* (image_prompt_type "V") and
      post-processing edit tasks — it is NOT the general recreate/control key.
    Anything in the user's advanced `settings` JSON is merged last (it wins).
    For the API adapter we also merge WanGP's own defaults for the model
    (get_default_settings) underneath these explicit fields.
    """
    settings: dict = {
        "model_type": job.get("model_type") or "",
        "prompt": job.get("prompt", ""),
        "resolution": job.get("resolution", "832x480"),
        "video_length": int(job.get("video_length") or 81),
        "num_inference_steps": int(job.get("num_inference_steps") or 30),
        "seed": int(job.get("seed") if job.get("seed") is not None else -1),
    }
    if job.get("negative_prompt"):
        settings["negative_prompt"] = job["negative_prompt"]

    mode = job.get("mode", "text_to_video")
    images = [str(p) for p in input_paths if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}]
    videos = [str(p) for p in input_paths if p.suffix.lower() in VIDEO_EXTS - {".gif"}]
    if mode == "image_to_video" and images:
        settings["image_start"] = images[0]
        settings["image_prompt_type"] = "S"
        if len(images) > 1:
            settings["image_end"] = images[1]
            settings["image_prompt_type"] = "SE"
    elif mode == "video_recreate" and videos:
        # Official control-video keys (docs/SETTINGS.md): video_guide, with
        # video_prompt_type flags (V=control video, +=guide2, *=guide3).
        settings["video_guide"] = videos[0]
        flags = "V"
        if len(videos) > 1:
            settings["video_guide2"] = videos[1]
            flags += "+"
        if len(videos) > 2:
            settings["video_guide3"] = videos[2]
            flags += "*"
        settings["video_prompt_type"] = flags
        if images:
            settings["image_refs"] = images[0] if len(images) == 1 else images

    extra = job.get("settings") or {}
    if isinstance(extra, dict):
        settings.update(extra)
    return settings


# --------------------------------------------------------------------------- #
# Downloaded WanGP checkout: status + real dry-run validation from the website
# --------------------------------------------------------------------------- #
def _entry_count(path: Path) -> int:
    try:
        return sum(1 for _ in path.iterdir()) if path.is_dir() else 0
    except OSError:
        return 0


def _short_git_commit(root: Path) -> str | None:
    if not (root / ".git").exists():
        return None
    try:
        out = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=5, check=False)
        value = out.stdout.strip()
        return value or None if out.returncode == 0 else None
    except Exception:
        return None


def wangp_checkout_info() -> dict:
    """Describe the downloaded WanGP checkout the website works against.

    The checkout defaults to <repo>/WanGP (see config.WANGP_ROOT); it is a
    local working copy for cli/api generation and dry-run validation, never
    something this repo vendors/commits.
    """
    root = Path(config.WANGP_ROOT)
    present = (root / "wgp.py").exists()
    return {
        "present": present,
        "root": str(root),
        "wgp_py": str(root / "wgp.py"),
        "commit": _short_git_commit(root) if present else None,
        "python": getattr(config, "WANGP_DRYRUN_PYTHON", config.WANGP_PYTHON),
        "mode": config.WANGP_MODE,
        "has_requirements": (root / "requirements.txt").exists(),
        "has_models_doc": (root / "docs" / "MODELS.md").exists(),
        "has_settings_doc": (root / "docs" / "SETTINGS.md").exists(),
        "counts": {name: _entry_count(root / name)
                   for name in ("models", "defaults", "profiles", "docs", "shared")},
        "note": ("Downloaded WanGP checkout used by cli/api modes and dry-run validation. "
                 "AI generation needs a GPU + model weights here, or the Colab bridge."),
    }


def validate_settings_with_wangp(job: dict, input_paths: list[Path]) -> dict:
    """Run settings built by build_settings() through the REAL downloaded
    WanGP: `wgp.py --process settings.json --dry-run --offline`.

    This validates the settings contract against WanGP itself (no generation,
    no downloads). On a GPU-less box wgp.py still hard-queries the CUDA
    capability at startup, so the throwaway wrapper below patches only that
    probe when CUDA is unavailable — the validation itself is WanGP's own.
    """
    root = Path(config.WANGP_ROOT)
    wgp = root / "wgp.py"
    if not wgp.exists():
        raise PipelineError(
            f"WanGP not found at {wgp}. Clone it there or set WANGP_ROOT=/path/to/WanGP")
    python = getattr(config, "WANGP_DRYRUN_PYTHON", config.WANGP_PYTHON)
    settings = build_settings(job, [Path(p) for p in input_paths])

    probe = subprocess.run([python, "-c", "import torch"],
                           capture_output=True, text=True, timeout=120)
    if probe.returncode != 0:
        detail = (probe.stderr or probe.stdout or "").strip()
        return {
            "ok": False, "valid": False, "returncode": probe.returncode, "python": python,
            "settings": settings, "output": detail[-2000:],
            "detail": (f"Python {python} cannot import torch — install WanGP's requirements "
                       "in that environment or set WANGP_DRYRUN_PYTHON=/path/to/python"),
        }

    work = config.OUTPUT_DIR / "wangp_validation" / uuid.uuid4().hex
    work.mkdir(parents=True, exist_ok=True)
    try:
        settings_path = work / "settings.json"
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        wrapper = work / "run_dryrun.py"
        wrapper.write_text(textwrap.dedent("""
            import runpy, sys
            import torch
            if not torch.cuda.is_available():
                torch.cuda.get_device_capability = lambda device=None: (8, 6)
            sys.argv = ["wgp.py", "--process", sys.argv[1], "--dry-run", "--offline"]
            runpy.run_path("wgp.py", run_name="__main__")
            """), encoding="utf-8")
        timeout = int(getattr(config, "WANGP_VALIDATE_TIMEOUT_SECONDS", 300) or 300)
        try:
            result = subprocess.run([python, str(wrapper), str(settings_path)],
                                    cwd=str(root), capture_output=True, text=True,
                                    timeout=timeout)
            output = (result.stdout or "") + (("\n" + result.stderr) if result.stderr else "")
            code = result.returncode
        except subprocess.TimeoutExpired as exc:
            def _tail(value) -> str:
                if isinstance(value, bytes):
                    return value.decode("utf-8", "replace")
                return value or ""

            output = _tail(exc.stdout) + _tail(exc.stderr)
            code = -1
            output += f"\nWanGP dry-run timed out after {timeout}s"
        valid = code == 0 and "[OK]" in output
        return {"ok": valid, "valid": valid, "returncode": code, "python": python,
                "settings": settings, "output": output[-4000:]}
    finally:
        shutil.rmtree(work, ignore_errors=True)


# --------------------------------------------------------------------------- #
# CLI pipeline: python wgp.py --process settings.json --output-dir OUT
# --------------------------------------------------------------------------- #
class CliPipeline:
    def run(self, job, input_paths, output_dir: Path, progress_cb, is_cancelled):
        output_dir.mkdir(parents=True, exist_ok=True)
        wgp = config.WANGP_ROOT / "wgp.py"
        if not wgp.exists():
            raise PipelineError(
                f"WanGP not found at {wgp}. Clone it there or set WANGP_ROOT=/path/to/WanGP"
            )
        settings = build_settings(job, input_paths)
        settings_path = output_dir / "settings.json"
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

        cmd = [config.WANGP_PYTHON, str(wgp), "--process", str(settings_path),
               "--output-dir", str(output_dir), "--verbose", "1", *config.WANGP_CLI_ARGS]
        progress_cb(2, f"Running: {' '.join(cmd[:3])} --process settings.json")
        before = {p.resolve() for p in output_dir.glob("*") if p.is_file()}

        proc = subprocess.Popen(
            cmd, cwd=str(config.WANGP_ROOT), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=1,
        )
        started = time.monotonic()
        assert proc.stdout is not None
        # Read stdout on a thread: a plain `for line in proc.stdout` blocks
        # forever on a silent/hung WanGP, so cancel/timeout checks placed in
        # the loop would never run. With a queue we poll timeouts/cancel
        # every 0.2s regardless of output, and keep a tail for error reports.
        line_q: queue.Queue = queue.Queue()

        def _reader() -> None:
            try:
                for _line in proc.stdout:
                    line_q.put(_line)
            finally:
                line_q.put(None)  # EOF sentinel

        threading.Thread(target=_reader, daemon=True, name="wangp-cli-reader").start()
        tail: deque[str] = deque(maxlen=30)

        def _tail_text() -> str:
            return "\n".join(tail)[-800:].strip()

        try:
            while True:
                if is_cancelled():
                    proc.terminate()
                    raise Cancelled()
                if config.WANGP_TIMEOUT_SECONDS and time.monotonic() - started > config.WANGP_TIMEOUT_SECONDS:
                    proc.kill()
                    try:
                        proc.wait(timeout=5)
                    except Exception:
                        pass
                    detail = f"\nLast WanGP output:\n{_tail_text()}" if tail else ""
                    raise PipelineError(f"WanGP CLI timed out after {config.WANGP_TIMEOUT_SECONDS}s{detail}")
                try:
                    line = line_q.get(timeout=0.2)
                except queue.Empty:
                    continue
                if line is None:
                    break
                tail.append(line.rstrip())
                m = PROGRESS_RE.search(line)
                if m and int(m.group(2)) > 0:
                    pct = max(3, min(97, int(int(m.group(1)) / int(m.group(2)) * 100)))
                    progress_cb(pct, line.strip()[:160])
                elif line.strip():
                    progress_cb(max(3, min(97, 5)), line.strip()[:160])
            code = proc.wait()
        except Cancelled:
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
            raise
        if code != 0:
            detail = f"\nLast WanGP output:\n{_tail_text()}" if tail else ""
            raise PipelineError(f"WanGP CLI exited with code {code}{detail}")

        outputs = [p for p in sorted(output_dir.glob("*"))
                   if p.is_file() and p.resolve() not in before and p.suffix.lower() in VIDEO_EXTS]
        if not outputs:  # some models write images/audio
            outputs = [p for p in sorted(output_dir.glob("*"))
                       if p.is_file() and p.resolve() not in before and p.name != "settings.json"]
        if not outputs:
            raise PipelineError("WanGP CLI finished but produced no new output files")
        progress_cb(100, "Done")
        return outputs


# --------------------------------------------------------------------------- #
# In-process Python API pipeline: shared.api.init / submit_task
# --------------------------------------------------------------------------- #
class ApiPipeline:
    def run(self, job, input_paths, output_dir: Path, progress_cb, is_cancelled):
        output_dir.mkdir(parents=True, exist_ok=True)
        root = str(config.WANGP_ROOT)
        if not (Path(root) / "wgp.py").exists():
            raise PipelineError(f"WanGP not found at {root}. Set WANGP_ROOT=/path/to/WanGP checkout")
        if root not in sys.path:
            sys.path.insert(0, root)
        try:
            from shared.api import init  # WanGP's documented API entrypoint (docs/API.md)
        except Exception as e:
            raise PipelineError(f"WanGP API unavailable (shared.api import failed): {e}") from e

        settings = build_settings(job, input_paths)
        last_pct = [0]

        def _report(pct, stage):
            # Monotonic: on_status (10%) must not drag a later progress back.
            pct = max(last_pct[0], max(3, min(97, int(pct))))
            last_pct[0] = pct
            progress_cb(pct, str(stage)[:160])

        class Callbacks:
            def on_status(self, status):
                if status:
                    _report(10, str(status).strip())

            def on_progress(self, update):
                # ProgressUpdate(progress, phase, status, current_step, total_steps)
                stage = getattr(update, "status", "") or getattr(update, "phase", "") or "Generating"
                cur, total = getattr(update, "current_step", None), getattr(update, "total_steps", None)
                if cur is not None and total:
                    stage = f"[{cur}/{total}] {stage}"
                _report(getattr(update, "progress", 0) or 0, stage)

            def on_stream(self, line):
                # Real payload is StreamMessage(stream, text) — accept str too.
                text = str(getattr(line, "text", line) or "")
                m = PROGRESS_RE.search(text)
                if m and int(m.group(2)) > 0:
                    _report(int(int(m.group(1)) / int(m.group(2)) * 100), text.strip())
                elif text.strip():
                    _report(5, text.strip())

        try:
            session = init(root=Path(root), output_dir=output_dir, callbacks=Callbacks(),
                           cli_args=list(config.WANGP_CLI_ARGS or []), console_output=False)
        except Exception as e:
            raise PipelineError(f"WanGP API session init failed: {e}") from e
        # Fill model defaults so required keys for this model_type exist.
        try:
            defaults = session.get_default_settings(settings.get("model_type", "")) or {}
            settings = {**defaults, **settings}
        except Exception:
            pass  # defaults are best-effort; our explicit fields still apply

        if is_cancelled():
            raise Cancelled()
        session_job = session.submit_task(settings, callbacks=Callbacks())

        # Poll result(timeout=...) in slices so cancel/timeout stay responsive
        # even if the WanGP task hangs (a bare result() would block forever).
        started = time.monotonic()
        timeout = float(config.WANGP_TIMEOUT_SECONDS or 0)
        result = None
        while result is None:
            if is_cancelled():
                try:
                    session_job.cancel()
                except Exception:
                    pass
                try:
                    session_job.result(timeout=5)  # brief wind-down grace
                except Exception:
                    pass
                raise Cancelled()
            if timeout and time.monotonic() - started > timeout:
                try:
                    session_job.cancel()
                except Exception:
                    pass
                raise PipelineError(f"WanGP API job timed out after {int(timeout)}s")
            try:
                result = session_job.result(timeout=0.5)
            except TimeoutError:
                continue
            except TypeError:
                # Alternate SessionJob without a timeout kwarg: poll `done`.
                if getattr(session_job, "done", False):
                    result = session_job.result()
                else:
                    time.sleep(0.5)

        if is_cancelled() or getattr(result, "cancelled", False):
            raise Cancelled()
        if not getattr(result, "success", False):
            # GenerationResult.errors: GenerationError(message, stage) — surface them.
            errors = [str(getattr(e, "message", e) or e).strip()
                      for e in (getattr(result, "errors", []) or [])]
            detail = "; ".join(e for e in errors if e)[:800]
            raise PipelineError(f"WanGP API task failed: {detail}" if detail
                                else "WanGP API task failed (no error details from WanGP)")
        outputs = [Path(p) for p in (getattr(result, "generated_files", []) or []) if Path(p).exists()]
        if not outputs:  # fall back to artifact paths
            outputs = [Path(a.path) for a in (getattr(result, "artifacts", ()) or [])
                       if getattr(a, "path", None) and Path(a.path).exists()]
        if not outputs:
            raise PipelineError("WanGP API finished but returned no generated files")
        progress_cb(100, "Done")
        return outputs

# --------------------------------------------------------------------------- #
# ffmpeg helper used by the Oris tools (probe, extract frame) and the tests.
# --------------------------------------------------------------------------- #
def _ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # pragma: no cover
        raise PipelineError("ffmpeg is needed: pip install 'imageio[ffmpeg]'") from exc


# --------------------------------------------------------------------------- #
# Colab GPU bridge pipeline: WanGP runs inside a Google Colab GPU runtime,
# this adapter submits settings+files over HTTP, polls, downloads outputs.
# Bridge: colab/wangp_colab_bridge.py — protocol:
#   POST /bridge/jobs          multipart(settings JSON, files[]) -> {job_id}
#   GET  /bridge/jobs/{id}     -> {status, progress, stage, error, outputs[]}
#   POST /bridge/jobs/{id}/cancel
#   GET  /bridge/jobs/{id}/outputs/{name}
# --------------------------------------------------------------------------- #
class ColabPipeline:
    @property
    def _base(self) -> str:
        return (config.WANGP_COLAB_URL or "").rstrip("/")

    def _request(self, method: str, path: str, body: bytes | None = None,
                 content_type: str | None = None, timeout: float = 30) -> bytes:
        req = urllib.request.Request(self._base + path, data=body, method=method)
        if config.WANGP_COLAB_TOKEN:
            req.add_header("X-Bridge-Token", config.WANGP_COLAB_TOKEN)
        if content_type:
            req.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace") if hasattr(e, "read") else ""
            raise PipelineError(f"Colab bridge HTTP {e.code} on {method} {path}: {detail}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise PipelineError(
                f"Colab bridge unreachable at {self._base or '(WANGP_COLAB_URL unset)'} ({e}) — "
                "is the Colab notebook/bridge still running, and is WANGP_COLAB_URL its current public URL?")

    def _json(self, method: str, path: str, body: bytes | None = None,
              content_type: str | None = None, timeout: float = 30) -> dict:
        try:
            return json.loads(self._request(method, path, body, content_type, timeout))
        except PipelineError:
            raise
        except Exception as e:
            raise PipelineError(f"Colab bridge returned invalid JSON on {method} {path}: {e}")

    @staticmethod
    def _multipart(settings_json: str, input_paths: list[Path]) -> tuple[bytes, str]:
        boundary = "----wangp-colab-" + uuid.uuid4().hex
        parts: list[bytes] = []
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"settings\"\r\n\r\n{settings_json}\r\n".encode())
        for p in input_paths:
            fname = Path(p).name.replace('"', "_")
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{fname}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode())
            parts.append(Path(p).read_bytes())
            parts.append(b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        return b"".join(parts), f"multipart/form-data; boundary={boundary}"

    def run(self, job, input_paths, output_dir: Path, progress_cb, is_cancelled):
        output_dir.mkdir(parents=True, exist_ok=True)
        if not self._base:
            raise PipelineError(
                "WANGP_MODE=colab but WANGP_COLAB_URL is not set — start "
                "colab/wangp_colab_bridge.py inside a Colab GPU runtime "
                "(see README 'GPU on Colab') and set WANGP_COLAB_URL to its public URL"
            )
        progress_cb(2, "Checking Colab bridge…")
        bridge_health = self._json("GET", "/bridge/health", timeout=15)
        if bridge_health.get("wan_found") is False:
            raise PipelineError(
                f"Colab bridge is reachable but WanGP was not found on the Colab runtime "
                f"(wan_root={bridge_health.get('wan_root')}) — run the notebook clone/install "
                "cell, or restart the bridge with --wan-root /path/to/WanGP")
        # Settings carry basenames only: input files travel with the request
        # and the bridge rewrites them to its local paths.
        settings = build_settings(job, [Path(Path(p).name) for p in input_paths])
        body, ctype = self._multipart(json.dumps(settings), list(input_paths))
        progress_cb(3, "Submitting job to the Colab GPU bridge…")
        submitted = self._json("POST", "/bridge/jobs", body, ctype, timeout=300)
        bridge_id = str(submitted.get("job_id") or "")
        if not bridge_id:
            raise PipelineError(f"Colab bridge did not return a job_id: {submitted!r}")

        started = time.monotonic()
        last_pct = -1
        poll_failures = 0
        while True:
            if is_cancelled():
                try:
                    self._request("POST", f"/bridge/jobs/{bridge_id}/cancel", b"", timeout=10)
                except Exception:
                    pass
                raise Cancelled()
            if config.WANGP_TIMEOUT_SECONDS and time.monotonic() - started > config.WANGP_TIMEOUT_SECONDS:
                try:
                    self._request("POST", f"/bridge/jobs/{bridge_id}/cancel", b"", timeout=10)
                except Exception:
                    pass
                raise PipelineError(f"Colab GPU job timed out after {config.WANGP_TIMEOUT_SECONDS}s")
            try:
                st = self._json("GET", f"/bridge/jobs/{bridge_id}")
                poll_failures = 0
            except PipelineError as e:
                # A tunnel blip shouldn't kill a GPU job still running remotely:
                # tolerate consecutive failures (~12s at the default 2s poll),
                # then fail with the bridge job id for diagnosis.
                poll_failures += 1
                if poll_failures >= 6:
                    raise PipelineError(
                        f"Lost connection to the Colab bridge after {poll_failures} retries "
                        f"(bridge job {bridge_id}): {e}")
                progress_cb(max(3, min(97, last_pct if last_pct >= 3 else 3)),
                            f"Bridge connection lost — retrying ({poll_failures}/6)…")
                time.sleep(max(0.05, float(config.WANGP_COLAB_POLL_SECONDS or 2)))
                continue
            status = str(st.get("status") or "")
            pct = st.get("progress")
            pct = int(pct) if isinstance(pct, (int, float)) else 0
            if pct != last_pct:
                last_pct = pct
                progress_cb(max(3, min(97, pct)), str(st.get("stage") or "Generating on Colab GPU…")[:160])
            if status == "succeeded":
                break
            if status == "failed":
                raise PipelineError(f"Colab GPU job failed: {st.get('error') or 'unknown error'}")
            if status == "cancelled":
                raise Cancelled()
            time.sleep(max(0.05, float(config.WANGP_COLAB_POLL_SECONDS or 2)))

        outputs: list[Path] = []
        for name in st.get("outputs") or []:
            safe = Path(str(name)).name
            if not safe:
                continue
            data = self._request("GET", f"/bridge/jobs/{bridge_id}/outputs/{urllib.parse.quote(safe)}", timeout=300)
            if not data:
                raise PipelineError(f"Colab bridge returned an empty output file: {safe}")
            dest = output_dir / safe
            n = 1
            while dest.exists():
                dest = output_dir / f"{dest.stem}_{n}{dest.suffix}"
                n += 1
            dest.write_bytes(data)
            outputs.append(dest)
        if not outputs:
            raise PipelineError("Colab GPU job succeeded but produced no downloadable outputs")
        progress_cb(100, "Done (Colab GPU bridge)")
        return outputs


_PIPELINES = {"cli": CliPipeline, "api": ApiPipeline, "colab": ColabPipeline}


def get_pipeline():
    cls = _PIPELINES.get(config.WANGP_MODE)
    if cls is None:
        raise PipelineError(f"Unknown WANGP_MODE={config.WANGP_MODE!r} (use cli|api|colab)")
    return cls()
