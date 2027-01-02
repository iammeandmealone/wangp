"""Pipeline adapters — one interface, four backends (cli, api, colab, tela).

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
4) TelaPipeline — the external sfumato-ai/tela binary (bare-metal C++/CUDA
   engine streaming weights from SSD under a VRAM budget; see docs/TELA.md):
   `tela render --checkpoint ... --prompt ... -o out.mp4` as a subprocess.
   MiniMax-H3 model_types get first-class dispatch; any other model_type is
   accepted too (generic mode-based dispatch, explicit checkpoint required —
   upstream tela only ships H3 weights, so non-H3 renders fail at the binary).
"""

from __future__ import annotations

import json
import os
import queue
import re
import signal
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


def _coerce_int(
    value, default: int, lo: int | None = None, hi: int | None = None
) -> int:
    """Best-effort int for job fields arriving from JSON/DB (may be str,
    None, bool, or garbage): fall back to `default`, then clamp to [lo, hi].
    Prevents a malformed job dict from crashing an adapter with a raw
    ValueError/TypeError deep inside settings/argv construction."""
    if isinstance(value, bool):
        return default
    try:
        n = int(value)
    except (TypeError, ValueError):
        try:
            n = int(float(value))  # tolerate "81.0"
        except (TypeError, ValueError):
            return default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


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
        "model_type": str(job.get("model_type") or ""),
        "prompt": str(job.get("prompt") or ""),
        "resolution": str(job.get("resolution") or "832x480"),
        "video_length": _coerce_int(job.get("video_length") or None, 81, 1, 100_000),
        "num_inference_steps": _coerce_int(
            job.get("num_inference_steps") or None, 30, 1, 10_000
        ),
        "seed": _coerce_int(job.get("seed") if job.get("seed") is not None else -1, -1),
    }
    if job.get("negative_prompt"):
        settings["negative_prompt"] = str(job["negative_prompt"])

    mode = job.get("mode", "text_to_video")
    paths = [Path(p) for p in input_paths]
    images = [
        str(p) for p in paths if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    ]
    videos = [str(p) for p in paths if p.suffix.lower() in VIDEO_EXTS - {".gif"}]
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
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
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
        "counts": {
            name: _entry_count(root / name)
            for name in ("models", "defaults", "profiles", "docs", "shared")
        },
        "note": (
            "Downloaded WanGP checkout used by cli/api modes and dry-run validation. "
            "AI generation needs a GPU + model weights here, or the Colab bridge."
        ),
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
            f"WanGP not found at {wgp}. Clone it there or set WANGP_ROOT=/path/to/WanGP"
        )
    python = getattr(config, "WANGP_DRYRUN_PYTHON", config.WANGP_PYTHON)
    settings = build_settings(job, [Path(p) for p in input_paths])

    probe_timeout = int(
        getattr(config, "WANGP_VALIDATE_PROBE_TIMEOUT_SECONDS", 120) or 120
    )
    try:
        probe_code, probe_out = _run_bounded(
            [python, "-c", "import torch"], timeout=probe_timeout
        )
    except OSError as e:
        return {
            "ok": False,
            "valid": False,
            "returncode": -1,
            "python": python,
            "settings": settings,
            "output": str(e)[:2000],
            "detail": (
                f"Cannot run Python {python!r}: {e} — "
                "set WANGP_DRYRUN_PYTHON=/path/to/python"
            ),
        }
    if probe_code != 0:
        return {
            "ok": False,
            "valid": False,
            "returncode": probe_code,
            "python": python,
            "settings": settings,
            "output": probe_out.strip()[-2000:],
            "detail": (
                f"Python {python} cannot import torch — install WanGP's requirements "
                "in that environment or set WANGP_DRYRUN_PYTHON=/path/to/python"
            ),
        }

    work = config.OUTPUT_DIR / "wangp_validation" / uuid.uuid4().hex
    work.mkdir(parents=True, exist_ok=True)
    try:
        settings_path = work / "settings.json"
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        wrapper = work / "run_dryrun.py"
        wrapper.write_text(
            textwrap.dedent("""
            import runpy, sys
            import torch
            if not torch.cuda.is_available():
                torch.cuda.get_device_capability = lambda device=None: (8, 6)
            sys.argv = ["wgp.py", "--process", sys.argv[1], "--dry-run", "--offline"]
            runpy.run_path("wgp.py", run_name="__main__")
            """),
            encoding="utf-8",
        )
        timeout = int(getattr(config, "WANGP_VALIDATE_TIMEOUT_SECONDS", 300) or 300)
        try:
            code, output = _run_bounded(
                [python, str(wrapper), str(settings_path)],
                cwd=str(root),
                timeout=timeout,
            )
        except OSError as e:
            return {
                "ok": False,
                "valid": False,
                "returncode": -1,
                "python": python,
                "settings": settings,
                "output": str(e)[:2000],
            }
        valid = code == 0 and "[OK]" in output
        return {
            "ok": valid,
            "valid": valid,
            "returncode": code,
            "python": python,
            "settings": settings,
            "output": output[-4000:],
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _terminate_proc(proc: subprocess.Popen, grace: float = 5.0) -> None:
    """Stop a subprocess and always reap it: SIGTERM its process group,
    escalate to SIGKILL, and wait() so no zombie or orphaned grandchild
    (e.g. an ffmpeg muxer spawned by the renderer) outlives the job.
    Idempotent and safe to call on an already-exited process."""
    if proc.poll() is not None:
        return
    for sig, wait_s in ((signal.SIGTERM, grace), (signal.SIGKILL, 5.0)):
        try:
            os.killpg(proc.pid, sig)  # pgid == pid (start_new_session=True)
        except OSError:
            try:
                proc.send_signal(sig)
            except Exception:
                pass
        try:
            proc.wait(timeout=wait_s)
            return
        except subprocess.TimeoutExpired:
            continue
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def _pump_process(proc: subprocess.Popen, *, label: str, progress_cb, is_cancelled):
    """Drive a renderer subprocess to completion (shared by cli + tela).

    Streams stdout on a reader thread (a plain ``for line in proc.stdout``
    would block forever on a hung renderer, so cancel/timeout checks in the
    loop would never run), polls cancel/timeout every 0.2s, reports
    ``[step/total]`` progress, and — via the finally — always terminates
    and reaps the process group, even if ``progress_cb`` raises or the run
    is cancelled/times out. Returns ``(exit_code, tail_text)`` where
    tail_text is the last output (for error reports)."""
    started = time.monotonic()
    assert proc.stdout is not None
    line_q: queue.Queue = queue.Queue()

    def _reader() -> None:
        try:
            for _line in proc.stdout:
                line_q.put(_line)
        finally:
            line_q.put(None)  # EOF sentinel

    threading.Thread(target=_reader, daemon=True, name=f"{label}-reader").start()
    tail: deque[str] = deque(maxlen=30)

    def _tail_text() -> str:
        return "\n".join(tail)[-800:].strip()

    try:
        while True:
            if is_cancelled():
                raise Cancelled()
            if (
                config.WANGP_TIMEOUT_SECONDS
                and time.monotonic() - started > config.WANGP_TIMEOUT_SECONDS
            ):
                detail = f"\nLast {label} output:\n{_tail_text()}" if tail else ""
                raise PipelineError(
                    f"{label} timed out after {config.WANGP_TIMEOUT_SECONDS}s{detail}"
                )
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
                progress_cb(5, line.strip()[:160])
        return proc.wait(), _tail_text()
    finally:
        if proc.poll() is None:
            _terminate_proc(proc)


def _run_bounded(cmd: list[str], *, cwd=None, timeout: float) -> tuple[int, str]:
    """Run a command to completion with a hard timeout and BOUNDED captured
    output (last lines only): unlike subprocess.run(capture_output=True), a
    runaway child spewing output can't grow memory without limit.
    Returns (exit_code, tail_text); exit_code is -1 on timeout (the output
    gains a timeout note). Raises OSError if the command can't be spawned."""
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        start_new_session=True,
    )
    tail: deque[str] = deque(maxlen=100)

    def _reader() -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                tail.append(line.rstrip()[:4000])
        except (OSError, ValueError):
            pass

    reader = threading.Thread(target=_reader, daemon=True, name="bounded-reader")
    reader.start()
    deadline = time.monotonic() + timeout
    try:
        while True:
            code = proc.poll()
            if code is not None:
                break
            if time.monotonic() > deadline:
                _terminate_proc(proc)
                reader.join(timeout=2)
                text = "\n".join(tail)
                return -1, f"{text}\n(timed out after {int(timeout)}s)".strip()[-8000:]
            time.sleep(0.1)
        reader.join(timeout=2)  # drain the pipe so the final lines aren't lost
        return code, "\n".join(tail)[-8000:]
    finally:
        if proc.poll() is None:
            _terminate_proc(proc)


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

        cmd = [
            config.WANGP_PYTHON,
            str(wgp),
            "--process",
            str(settings_path),
            "--output-dir",
            str(output_dir),
            "--verbose",
            "1",
            *config.WANGP_CLI_ARGS,
        ]
        progress_cb(2, f"Running: {' '.join(cmd[:3])} --process settings.json")
        before = {p.resolve() for p in output_dir.glob("*") if p.is_file()}

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(config.WANGP_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
        except OSError as e:
            raise PipelineError(
                f"Cannot start WanGP ({config.WANGP_PYTHON!r}): {e} — check WANGP_PYTHON"
            ) from e
        code, tail_text = _pump_process(
            proc, label="WanGP CLI", progress_cb=progress_cb, is_cancelled=is_cancelled
        )
        if code != 0:
            detail = f"\nLast WanGP output:\n{tail_text}" if tail_text else ""
            raise PipelineError(f"WanGP CLI exited with code {code}{detail}")

        outputs = [
            p
            for p in sorted(output_dir.glob("*"))
            if p.is_file()
            and p.resolve() not in before
            and p.suffix.lower() in VIDEO_EXTS
        ]
        if not outputs:  # some models write images/audio
            outputs = [
                p
                for p in sorted(output_dir.glob("*"))
                if p.is_file()
                and p.resolve() not in before
                and p.name != "settings.json"
            ]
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
            raise PipelineError(
                f"WanGP not found at {root}. Set WANGP_ROOT=/path/to/WanGP checkout"
            )
        if root not in sys.path:
            sys.path.insert(0, root)
        try:
            from shared.api import (
                init,
            )  # WanGP's documented API entrypoint (docs/API.md)
        except Exception as e:
            raise PipelineError(
                f"WanGP API unavailable (shared.api import failed): {e}"
            ) from e

        settings = build_settings(job, input_paths)
        last_pct = [0]

        def _report(pct, stage):
            # Monotonic: on_status (10%) must not drag a later progress back.
            # WanGP callbacks are external code: never let a non-numeric
            # progress value crash the task from inside a callback.
            try:
                pct = int(float(pct))
            except (TypeError, ValueError):
                pct = last_pct[0]
            pct = max(last_pct[0], max(3, min(97, pct)))
            last_pct[0] = pct
            progress_cb(pct, str(stage)[:160])

        class Callbacks:
            def on_status(self, status):
                if status:
                    _report(10, str(status).strip())

            def on_progress(self, update):
                # ProgressUpdate(progress, phase, status, current_step, total_steps)
                stage = (
                    getattr(update, "status", "")
                    or getattr(update, "phase", "")
                    or "Generating"
                )
                cur, total = (
                    getattr(update, "current_step", None),
                    getattr(update, "total_steps", None),
                )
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
            session = init(
                root=Path(root),
                output_dir=output_dir,
                callbacks=Callbacks(),
                cli_args=list(config.WANGP_CLI_ARGS or []),
                console_output=False,
            )
        except Exception as e:
            raise PipelineError(f"WanGP API session init failed: {e}") from e
        # Fill model defaults so required keys for this model_type exist.
        try:
            defaults = (
                session.get_default_settings(settings.get("model_type", "")) or {}
            )
            settings = {**defaults, **settings}
        except Exception:
            pass  # defaults are best-effort; our explicit fields still apply

        if is_cancelled():
            raise Cancelled()
        try:
            session_job = session.submit_task(settings, callbacks=Callbacks())
        except Exception as e:
            raise PipelineError(f"WanGP API submit_task failed: {e}") from e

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
            errors = [
                str(getattr(e, "message", e) or e).strip()
                for e in (getattr(result, "errors", []) or [])
            ]
            detail = "; ".join(e for e in errors if e)[:800]
            raise PipelineError(
                f"WanGP API task failed: {detail}"
                if detail
                else "WanGP API task failed (no error details from WanGP)"
            )
        outputs = [
            Path(p)
            for p in (getattr(result, "generated_files", []) or [])
            if Path(p).exists()
        ]
        if not outputs:  # fall back to artifact paths
            outputs = [
                Path(a.path)
                for a in (getattr(result, "artifacts", ()) or [])
                if getattr(a, "path", None) and Path(a.path).exists()
            ]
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


_AUDIO_INPUT_EXTS = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac"}
_MUXABLE_VIDEO_EXTS = {".mp4", ".mov", ".mkv"}


_POSTER_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv"}


def poster_path_for(video_path) -> Path:
    """Thumbnail path for a video output: <stem>.jpg beside the video."""
    return Path(video_path).with_suffix(".jpg")


def extract_poster(video_path) -> Path | None:
    """Best-effort thumbnail: one frame (t=1s, falling back to t=0) of a
    finished video -> <stem>.jpg beside it. Never raises — a missing
    poster is cosmetic (the UI just plays the video). Tiny placeholder
    files are skipped without invoking ffmpeg at all."""
    try:
        video = Path(video_path)
        if video.suffix.lower() not in _POSTER_VIDEO_EXTS or not video.is_file():
            return None
        poster = poster_path_for(video)
        if poster.is_file() and poster.stat().st_size:
            return poster  # already extracted (cached beside the video)
        if video.stat().st_size < 4096:
            return None
        exe = _ffmpeg_exe()
    except Exception:
        return None
    tmp = poster.with_name(poster.stem + ".tmp.jpg")
    for seek in ("1", "0"):
        try:
            cmd = [
                exe,
                "-y",
                "-i",
                str(video),
                "-ss",
                seek,
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(tmp),
            ]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if r.returncode == 0 and tmp.is_file() and tmp.stat().st_size:
                os.replace(tmp, poster)
                return poster
        except Exception:
            break
        finally:
            tmp.unlink(missing_ok=True)
    return None


def mix_soundtrack(input_paths, outputs, progress_cb=None) -> list[Path]:
    """Mix the job's first audio input onto its first video output, in place.

    A song/soundtrack attached to a job (Oris chat, Create form, Flow) rides
    along as an input file; the video models render silent picture, so after
    generation we mux the audio onto the finished video ourselves: stream-copy
    the video, re-encode the audio as AAC, pad with silence if the song is
    shorter than the video (apad + -shortest keeps the full video length),
    and replace the output file — same path and filename, so nothing that
    referenced the output name changes.

    Best-effort by design: no audio input, no muxable video output, a corrupt
    audio file, or a missing/broken ffmpeg all leave the outputs exactly as
    the adapter produced them. Mixing must never fail a completed job.
    """
    tmp: Path | None = None
    try:
        audio = next(
            (
                Path(p)
                for p in input_paths
                if Path(p).suffix.lower() in _AUDIO_INPUT_EXTS and Path(p).is_file()
            ),
            None,
        )
        if audio is None:
            return outputs
        video = next(
            (
                Path(p)
                for p in outputs
                if Path(p).suffix.lower() in _MUXABLE_VIDEO_EXTS and Path(p).is_file()
            ),
            None,
        )
        if video is None:
            return outputs
        if progress_cb is not None:
            progress_cb(98, "Mixing soundtrack")
        tmp = video.with_name(video.stem + ".soundtrack" + video.suffix)
        cmd = [
            _ffmpeg_exe(),
            "-y",
            "-i",
            str(video),
            "-i",
            str(audio),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-af",
            "apad",
            "-shortest",
            str(tmp),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True)
            return outputs
        os.replace(tmp, video)  # same name/path: the output keeps its name
        tmp = None
        return outputs
    except Exception:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        return outputs


# --------------------------------------------------------------------------- #
# Colab GPU bridge pipeline: WanGP runs inside a Google Colab GPU runtime,
# this adapter submits settings+files over HTTP, polls, downloads outputs.
# Bridge: colab/wangp_colab_bridge.py — protocol:
#   POST /bridge/jobs          multipart(settings JSON, files[]) -> {job_id}
#   GET  /bridge/jobs/{id}     -> {status, progress, stage, error, outputs[]}
#   POST /bridge/jobs/{id}/cancel
#   GET  /bridge/jobs/{id}/outputs/{name}
# --------------------------------------------------------------------------- #
# Mirror the bridge's default caps (BRIDGE_MAX_FILES /
# BRIDGE_MAX_SETTINGS_CHARS in colab/wangp_colab_bridge.py): fail fast
# locally instead of after an upload. A bridge started with larger env
# caps still enforces its own limits server-side.
_COLAB_MAX_FILES = 10
_COLAB_MAX_SETTINGS_CHARS = 1_000_000


class ColabPipeline:
    @property
    def _base(self) -> str:
        return (config.WANGP_COLAB_URL or "").rstrip("/")

    def _request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        content_type: str | None = None,
        timeout: float = 30,
        limit: int = 8 * 1024 * 1024,
    ) -> bytes:
        req = urllib.request.Request(self._base + path, data=body, method=method)
        if config.WANGP_COLAB_TOKEN:
            req.add_header("X-Bridge-Token", config.WANGP_COLAB_TOKEN)
        if content_type:
            req.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read(limit + 1)
        except urllib.error.HTTPError as e:
            detail = (
                e.read(300).decode("utf-8", "replace") if hasattr(e, "read") else ""
            )
            raise PipelineError(
                f"Colab bridge HTTP {e.code} on {method} {path}: {detail}"
            )
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise PipelineError(
                f"Colab bridge unreachable at {self._base or '(WANGP_COLAB_URL unset)'} ({e}) — "
                "is the Colab notebook/bridge still running, and is WANGP_COLAB_URL its current public URL?"
            )
        if len(data) > limit:
            raise PipelineError(
                f"Colab bridge response too large on {method} {path} (>{limit} bytes)"
            )
        return data

    def _json(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        content_type: str | None = None,
        timeout: float = 30,
    ) -> dict:
        try:
            return json.loads(self._request(method, path, body, content_type, timeout))
        except PipelineError:
            raise
        except Exception as e:
            raise PipelineError(
                f"Colab bridge returned invalid JSON on {method} {path}: {e}"
            )

    def _download(
        self, path: str, dest: Path, is_cancelled, timeout: float = 300
    ) -> None:
        """Stream one bridge output file to `dest` (bounded memory, and
        cancel-responsive between chunks — unlike one buffered read of the
        whole file). Any failure/cancel removes the partial file."""
        req = urllib.request.Request(self._base + path, method="GET")
        if config.WANGP_COLAB_TOKEN:
            req.add_header("X-Bridge-Token", config.WANGP_COLAB_TOKEN)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                started = time.monotonic()
                with dest.open("wb") as f:
                    while True:
                        if is_cancelled():
                            raise Cancelled()
                        if time.monotonic() - started > timeout:
                            raise PipelineError(
                                f"Colab bridge output download timed out after {int(timeout)}s: {path}"
                            )
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
        except urllib.error.HTTPError as e:
            dest.unlink(missing_ok=True)
            detail = (
                e.read(300).decode("utf-8", "replace") if hasattr(e, "read") else ""
            )
            raise PipelineError(
                f"Colab bridge HTTP {e.code} downloading {path}: {detail}"
            ) from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            dest.unlink(missing_ok=True)
            raise PipelineError(
                f"Colab bridge output download failed ({path}): {e}"
            ) from e
        except BaseException:
            dest.unlink(missing_ok=True)
            raise

    @staticmethod
    def _multipart(settings_json: str, input_paths: list[Path]) -> tuple[bytes, str]:
        boundary = "----wangp-colab-" + uuid.uuid4().hex
        parts: list[bytes] = []
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="settings"\r\n\r\n{settings_json}\r\n'.encode()
        )
        for p in input_paths:
            fname = Path(p).name.replace('"', "_").replace("\r", "_").replace("\n", "_")
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{fname}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
            )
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
        # Fail fast, locally: the bridge rejects over-cap submissions only
        # after receiving them — check the total here first so a clear error
        # beats a mid-upload HTTP 413 (and bounds the in-memory body).
        cap = int(getattr(config, "MAX_UPLOAD_MB", 512) or 512) * 1024 * 1024
        if len(input_paths) > _COLAB_MAX_FILES:
            raise PipelineError(
                f"Colab job has {len(input_paths)} input files, over the "
                f"{_COLAB_MAX_FILES}-file limit (BRIDGE_MAX_FILES) — the bridge "
                "would reject this submission"
            )
        total_in = 0
        for p in input_paths:
            try:
                total_in += Path(p).stat().st_size
            except OSError as e:
                raise PipelineError(
                    f"Colab job input missing or unreadable: {p} ({e})"
                ) from e
        if total_in > cap:
            raise PipelineError(
                f"Colab job inputs total {total_in} bytes, over the {cap}-byte limit "
                "(WANGP_MAX_UPLOAD_MB) — the bridge would reject this submission"
            )
        # Settings carry basenames only: input files travel with the request
        # and the bridge rewrites them to its local paths. Serialize once,
        # here, so the bridge's settings-size cap also fails fast — before
        # the health round-trip and before _multipart reads every input
        # file into memory.
        settings = build_settings(job, [Path(Path(p).name) for p in input_paths])
        settings_json = json.dumps(settings)
        if len(settings_json) > _COLAB_MAX_SETTINGS_CHARS:
            raise PipelineError(
                f"Colab job settings are {len(settings_json)} chars, over the "
                f"{_COLAB_MAX_SETTINGS_CHARS}-char limit "
                "(BRIDGE_MAX_SETTINGS_CHARS) — the bridge would reject "
                "this submission"
            )
        progress_cb(2, "Checking Colab bridge…")
        bridge_health = self._json("GET", "/bridge/health", timeout=15)
        if bridge_health.get("wan_found") is False:
            raise PipelineError(
                f"Colab bridge is reachable but WanGP was not found on the Colab runtime "
                f"(wan_root={bridge_health.get('wan_root')}) — run the notebook clone/install "
                "cell, or restart the bridge with --wan-root /path/to/WanGP"
            )
        body, ctype = self._multipart(settings_json, list(input_paths))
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
                    self._request(
                        "POST", f"/bridge/jobs/{bridge_id}/cancel", b"", timeout=10
                    )
                except Exception:
                    pass
                raise Cancelled()
            if (
                config.WANGP_TIMEOUT_SECONDS
                and time.monotonic() - started > config.WANGP_TIMEOUT_SECONDS
            ):
                try:
                    self._request(
                        "POST", f"/bridge/jobs/{bridge_id}/cancel", b"", timeout=10
                    )
                except Exception:
                    pass
                raise PipelineError(
                    f"Colab GPU job timed out after {config.WANGP_TIMEOUT_SECONDS}s"
                )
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
                        f"(bridge job {bridge_id}): {e}"
                    )
                progress_cb(
                    max(3, min(97, last_pct if last_pct >= 3 else 3)),
                    f"Bridge connection lost — retrying ({poll_failures}/6)…",
                )
                time.sleep(max(0.05, float(config.WANGP_COLAB_POLL_SECONDS or 2)))
                continue
            status = str(st.get("status") or "")
            pct = st.get("progress")
            pct = int(pct) if isinstance(pct, (int, float)) else 0
            if pct != last_pct:
                last_pct = pct
                progress_cb(
                    max(3, min(97, pct)),
                    str(st.get("stage") or "Generating on Colab GPU…")[:160],
                )
            if status == "succeeded":
                break
            if status == "failed":
                raise PipelineError(
                    f"Colab GPU job failed: {st.get('error') or 'unknown error'}"
                )
            if status == "cancelled":
                raise Cancelled()
            time.sleep(max(0.05, float(config.WANGP_COLAB_POLL_SECONDS or 2)))

        outputs: list[Path] = []
        for name in st.get("outputs") or []:
            safe = Path(str(name)).name
            if not safe:
                continue
            dest = output_dir / safe
            n = 1
            while dest.exists():
                dest = output_dir / f"{dest.stem}_{n}{dest.suffix}"
                n += 1
            self._download(
                f"/bridge/jobs/{bridge_id}/outputs/{urllib.parse.quote(safe)}",
                dest,
                is_cancelled,
            )
            if not dest.exists() or dest.stat().st_size == 0:
                raise PipelineError(
                    f"Colab bridge returned an empty output file: {safe}"
                )
            outputs.append(dest)
        if not outputs:
            raise PipelineError(
                "Colab GPU job succeeded but produced no downloadable outputs"
            )
        progress_cb(100, "Done (Colab GPU bridge)")
        return outputs


# --------------------------------------------------------------------------- #
# tela pipeline: the external `tela render` binary (MiniMax-H3 first-class; any model via generic dispatch)
# --------------------------------------------------------------------------- #
# Upstream CLI shape (docs/TELA.md, checked against sfumato-ai/tela's docs):
#   tela render --checkpoint <file.safetensors> --prompt "..." --size WxH
#       --frames N [--seed S] [--first-frame IMG [--last-frame IMG]]
#       [--ref FILE[:weight] ...] [--audio generate|forced]
#       [--vram-budget BUDGET] -o out.mp4
# Checkpoint files live in $TELA_MODELS/diffusion_models/ after `tela pull`.
TELA_MODEL_FAMILIES = {
    "minimax_h3_fl2va_pruned": "fl2va",
    "minimax_h3_ref2va_pruned": "ref2va",
    "minimax_h3_control_pruned": "ref2va",  # control/recreate via guide-video refs
}


def _tela_checkpoint(model_type, settings=None) -> Path:
    """Resolve the checkpoint FILE for a model_type.

    Order: advanced-settings `tela_checkpoint`, then the
    TELA_CHECKPOINT_FL2VA/REF2VA env override (MiniMax-H3 families only;
    absolute path or a filename under diffusion_models/), then the single
    pulled file whose name starts with the model_type. Any model_type is
    accepted — the MiniMax-H3 families are first-class, others resolve the
    same way but (upstream tela shipping only H3 weights) normally need an
    explicit `tela_checkpoint`. Anything unresolved is a hard, explainable
    error.
    """
    model_type = model_type or ""
    family = TELA_MODEL_FAMILIES.get(model_type)
    diffusion = Path(getattr(config, "TELA_MODELS_DIR", "")) / "diffusion_models"
    settings = settings if isinstance(settings, dict) else {}
    overrides = [str(settings.get("tela_checkpoint") or "").strip()]
    if family:
        overrides.append(
            str(getattr(config, f"TELA_CHECKPOINT_{family.upper()}", "") or "").strip()
        )
    for raw in overrides:
        if not raw:
            continue
        cand = Path(raw).expanduser()
        if not cand.is_absolute():
            cand = diffusion / cand
        if cand.exists():
            return cand
        hint = (
            f"pull it with `tela pull {family}` or fix the configured path"
            if family
            else "fix the configured path"
        )
        raise PipelineError(
            f"tela checkpoint configured but not found: {cand} — {hint} (see docs/TELA.md)"
        )
    for_label = f" for {model_type}" if model_type else ""
    candidates = (
        sorted(diffusion.glob(f"{model_type}*.safetensors"))
        if model_type and diffusion.is_dir()
        else []
    )
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        if family:
            tail = f"pull one with `tela pull {family}` (see docs/TELA.md)"
        else:
            tail = (
                "upstream tela only ships MiniMax-H3 weights — set "
                "`tela_checkpoint` in advanced settings to a checkpoint file, "
                "or place a `<model_type>*.safetensors` file here (see docs/TELA.md)"
            )
        raise PipelineError(f"no tela checkpoint{for_label} in {diffusion} — {tail}")
    if family:
        tail = f"set TELA_CHECKPOINT_{family.upper()} to pick one"
    else:
        tail = "set `tela_checkpoint` in advanced settings to pick one"
    raise PipelineError(
        f"multiple tela checkpoints match{for_label} in {diffusion} "
        f"({', '.join(c.name for c in candidates[:4])}) — {tail}"
    )


def build_tela_command(
    job: dict, input_paths, checkpoint, output_path, binary=None
) -> list[str]:
    """Map a website job -> `tela render` argv (pure; unit-tested).

    FL2VA (text/image-to-video): --first-frame/--last-frame from uploads.
    Ref2VA (recreate/control): guide video(s) + reference images as --ref,
    --audio forced when a guide video is present. Seed -1 (random) omits
    --seed. Advanced settings may add `tela_vram_budget` / `tela_args` (list,
    appended verbatim before -o) as the escape hatch for upstream flag drift.
    Any other model_type uses generic mode-based dispatch (first/last-frame
    for image_to_video, --ref for video_recreate).
    """
    model_type = job.get("model_type") or ""
    family = TELA_MODEL_FAMILIES.get(model_type)  # None for non-H3: generic dispatch
    settings = job.get("settings") if isinstance(job.get("settings"), dict) else {}
    paths = [Path(p) for p in input_paths]
    images = [
        str(p) for p in paths if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    ]
    videos = [str(p) for p in paths if p.suffix.lower() in VIDEO_EXTS - {".gif"}]
    mode = job.get("mode", "text_to_video")
    seed = _coerce_int(job.get("seed"), -1)
    cmd = [
        binary or getattr(config, "TELA_BIN", "tela"),
        "render",
        "--checkpoint",
        str(checkpoint),
        "--prompt",
        str(job.get("prompt") or ""),
        "--size",
        str(job.get("resolution") or "832x480"),
        "--frames",
        str(_coerce_int(job.get("video_length") or None, 81, 1, 100_000)),
    ]
    if seed >= 0:
        cmd += ["--seed", str(seed)]
    vram = str(
        settings.get("tela_vram_budget")
        or getattr(config, "TELA_VRAM_BUDGET", "")
        or ""
    ).strip()
    if vram:
        cmd += ["--vram-budget", vram]
    extra = settings.get("tela_args")
    if isinstance(extra, list):
        cmd += [str(a) for a in extra]
    if family == "fl2va":
        if mode == "image_to_video" and images:
            cmd += ["--first-frame", images[0]]
            if len(images) > 1:
                cmd += ["--last-frame", images[1]]
        cmd += ["--audio", "generate"]
    elif family == "ref2va":
        refs = (videos if mode == "video_recreate" else []) + images
        for ref in refs:
            cmd += ["--ref", ref]
        cmd += [
            "--audio",
            "forced" if (mode == "video_recreate" and videos) else "generate",
        ]
    else:  # any other model_type: generic dispatch by mode
        if mode == "image_to_video" and images:
            cmd += ["--first-frame", images[0]]
            if len(images) > 1:
                cmd += ["--last-frame", images[1]]
        elif mode == "video_recreate":
            for ref in videos + images:
                cmd += ["--ref", ref]
        cmd += [
            "--audio",
            "forced" if (mode == "video_recreate" and videos) else "generate",
        ]
    cmd += ["-o", str(output_path)]
    return cmd


def tela_info() -> dict:
    """Secret-free status for /api/health: binary present? checkpoints pulled?"""
    binary = getattr(config, "TELA_BIN", "tela")
    models_dir = Path(getattr(config, "TELA_MODELS_DIR", "") or "")
    diffusion = models_dir / "diffusion_models"
    checkpoints = (
        [c.name for c in sorted(diffusion.glob("minimax_h3*.safetensors"))]
        if diffusion.is_dir()
        else []
    )
    return {
        "binary": binary,
        "found": bool(shutil.which(binary)) or Path(binary).exists(),
        "models_dir": str(models_dir),
        "checkpoints": checkpoints,
        "vram_budget": getattr(config, "TELA_VRAM_BUDGET", "") or "",
        "supported_models": sorted(TELA_MODEL_FAMILIES),
        "note": (
            "External sfumato-ai/tela binary; low-VRAM weight streaming. "
            "MiniMax-H3 families (supported_models) get first-class dispatch; "
            "other model_types are accepted with generic dispatch but need an "
            "explicit checkpoint (upstream tela only ships H3 weights). "
            "See docs/TELA.md (installed + GPU-proven separately from this adapter)."
        ),
    }


class TelaPipeline:
    """`tela render` subprocess: same streaming/cancel/timeout discipline as
    CliPipeline (reader thread so a silent process can't block cancel checks)."""

    def run(self, job, input_paths, output_dir: Path, progress_cb, is_cancelled):
        output_dir.mkdir(parents=True, exist_ok=True)
        settings = job.get("settings") if isinstance(job.get("settings"), dict) else {}
        checkpoint = _tela_checkpoint(job.get("model_type") or "", settings)
        binary = getattr(config, "TELA_BIN", "tela")
        resolved = shutil.which(binary) or (binary if Path(binary).exists() else None)
        if not resolved:
            raise PipelineError(
                f"tela binary not found ({binary!r}). Install tela per docs/TELA.md "
                "or set TELA_BIN=/path/to/tela"
            )
        output_path = output_dir / "tela_output.mp4"
        output_path.unlink(missing_ok=True)
        cmd = build_tela_command(
            job, input_paths, checkpoint, output_path, binary=resolved
        )
        progress_cb(2, "Running: tela render (MiniMax-H3, low-VRAM streaming)")

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
        except OSError as e:
            raise PipelineError(
                f"Cannot start tela ({binary!r}): {e} — see docs/TELA.md"
            ) from e
        code, tail_text = _pump_process(
            proc, label="tela", progress_cb=progress_cb, is_cancelled=is_cancelled
        )
        if code != 0:
            detail = f"\nLast tela output:\n{tail_text}" if tail_text else ""
            raise PipelineError(f"tela exited with code {code}{detail}")
        if not output_path.exists() or output_path.stat().st_size == 0:
            raise PipelineError("tela finished but produced no output file")
        progress_cb(100, "Done (tela)")
        return [output_path]


_PIPELINES = {
    "cli": CliPipeline,
    "api": ApiPipeline,
    "colab": ColabPipeline,
    "tela": TelaPipeline,
}


class NativePipeline:
    """Antwan Native: our own from-scratch model (backend/app/native_model.py).

    Selected per job by model_type (see get_pipeline), regardless of the
    instance WANGP_MODE — selecting "Antwan Native v1" in Create always
    runs our model on CPU; every other model_type follows the configured
    WanGP/tela mode. Honest scope: a tiny synthetic world (one block),
    seeded by the prompt/job seed — deterministic per seed.
    """

    def run(self, job, input_paths, output_dir: Path, progress_cb, is_cancelled):
        from . import native_model
        from .models_catalog import NATIVE_MODEL_TYPE

        if (job.get("model_type") or "") != NATIVE_MODEL_TYPE:
            raise PipelineError("NativePipeline selected for a non-native job")
        output_dir.mkdir(parents=True, exist_ok=True)
        try:
            seed = int(job.get("seed") if job.get("seed") is not None else -1)
        except (TypeError, ValueError):
            seed = -1
        if seed < 0:
            seed = native_model.seed_for_prompt(job.get("prompt") or "")
        try:
            n_frames = int(job.get("video_length") or 81)
        except (TypeError, ValueError):
            n_frames = 81
        n_frames = max(12, min(n_frames, 240))
        width, height = 832, 480
        try:
            w_raw, h_raw = str(job.get("resolution") or "").lower().split("x", 1)
            width = max(64, int(w_raw) // 2 * 2)
            height = max(64, int(h_raw) // 2 * 2)
        except (TypeError, ValueError):
            pass

        def _progress(pct: int) -> None:
            progress_cb(3 + int(int(pct) * 0.9), "Antwan Native")

        try:
            frames = native_model.generate_frames(
                seed, n_frames, _progress, is_cancelled
            )
        except RuntimeError as exc:
            if is_cancelled():
                raise Cancelled() from exc
            raise PipelineError(f"Antwan Native generation failed: {exc}") from exc
        if is_cancelled():
            raise Cancelled()
        progress_cb(95, "Rendering video")
        out = output_dir / f"antwan_native_{seed}.mp4"
        native_model.render_mp4(frames, out, width, height)
        return [out]


def get_pipeline(job=None):
    """Pipeline for a job (or the instance default when job is None).

    Antwan's own model (model_type=antwan_native_v1) always routes to
    NativePipeline regardless of WANGP_MODE; everything else follows the
    configured mode (cli|api|colab|tela)."""
    if job is not None:
        from .models_catalog import NATIVE_MODEL_TYPE

        if (job.get("model_type") or "") == NATIVE_MODEL_TYPE:
            return NativePipeline()
    cls = _PIPELINES.get(config.WANGP_MODE)
    if cls is None:
        raise PipelineError(
            f"Unknown WANGP_MODE={config.WANGP_MODE!r} (use cli|api|colab|tela)"
        )
    return cls()
