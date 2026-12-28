"""Pipeline adapters — one interface, three backends.

Every adapter implements:
    run(job, input_paths, output_dir, progress_cb, is_cancelled) -> list[Path]

progress_cb(pct:int, stage:str) updates the website job row.
is_cancelled() -> bool lets the worker stop a run.

1) FakePipeline — simulates denoising, copies an uploaded video or renders a
   text GIF (Pillow) as output. Lets the whole website run/test with no GPU.
2) CliPipeline  — the documented headless path:
       python wgp.py --process settings.json --output-dir OUT
   We build the settings.json WanGP's "Export Settings" button produces,
   stream stdout, parse "[step/total]" progress, handle cancel/timeout.
3) ApiPipeline  — the documented in-process path:
       from shared.api import init
       session = init(root=WanGP_ROOT, output_dir=...)
       job = session.submit_task(settings, callbacks=...)
       result = job.result()   # result.success, result.generated_files
   Required when WanGP is *not* run as a subprocess (plugins, embedding).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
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
# Fake pipeline (demo / CI)
# --------------------------------------------------------------------------- #
class FakePipeline:
    def run(self, job, input_paths, output_dir: Path, progress_cb, is_cancelled):
        output_dir.mkdir(parents=True, exist_ok=True)
        total = max(config.FAKE_SECONDS, 0.5)
        stages = [(5, "Loading model"), (15, "Encoding reference"), (80, "Denoising"), (95, "VAE decoding"), (100, "Done")]
        start = time.monotonic()
        while True:
            if is_cancelled():
                raise Cancelled()
            elapsed = time.monotonic() - start
            pct = min(99, int(elapsed / total * 100))
            stage = next((s for limit, s in stages if pct <= limit), "Denoising")
            progress_cb(pct, stage)
            if elapsed >= total:
                break
            time.sleep(0.1)
        if is_cancelled():
            raise Cancelled()

        video_inputs = [p for p in input_paths if p.suffix.lower() in VIDEO_EXTS]
        if video_inputs:
            # "Recreated" output: in fake mode we copy the reference so the
            # player/download flow is exercised end-to-end.
            dest = output_dir / f"recreated_{job['id'][:8]}{video_inputs[0].suffix.lower()}"
            shutil.copyfile(video_inputs[0], dest)
            progress_cb(100, "Done (fake pipeline)")
            return [dest]

        if job.get("mode") == "text_to_image":
            dest = output_dir / f"generated_{job['id'][:8]}.png"
            self._render_text_png(job.get("prompt", "WanGP"), dest)
            progress_cb(100, "Done (fake pipeline)")
            return [dest]

        dest = output_dir / f"generated_{job['id'][:8]}.gif"
        self._render_text_gif(job.get("prompt", "WanGP"), dest, is_cancelled)
        progress_cb(100, "Done (fake pipeline)")
        return [dest]

    @staticmethod
    def _render_text_png(prompt: str, dest: Path) -> None:
        try:
            from PIL import Image, ImageDraw
        except ImportError as exc:  # pragma: no cover
            raise PipelineError("Fake pipeline needs Pillow: pip install pillow") from exc
        img = Image.new("RGB", (512, 320), (24, 32, 64))
        d = ImageDraw.Draw(img)
        d.ellipse([226, 110, 286, 170], fill=(255, 190, 60))
        d.text((16, 280), (prompt or "generated image")[:70], fill=(255, 255, 255))
        d.text((16, 16), "FAKE image (no GPU pipeline)", fill=(160, 200, 255))
        img.save(dest)

    @staticmethod
    def _render_text_gif(prompt: str, dest: Path, is_cancelled) -> None:
        try:
            from PIL import Image, ImageDraw
        except ImportError as exc:  # pragma: no cover
            raise PipelineError("Fake pipeline needs Pillow: pip install pillow") from exc
        frames, w, h = [], 320, 180
        label = (prompt or "generated video")[:60]
        for i in range(12):
            if is_cancelled():
                raise Cancelled()
            img = Image.new("RGB", (w, h), (18 + i * 8, 24, 48 + i * 10))
            d = ImageDraw.Draw(img)
            d.ellipse([140 + i * 4, 60, 180 + i * 4, 100], fill=(255, 190, 60))
            d.text((12, 140), label, fill=(255, 255, 255))
            d.text((12, 12), f"FAKE  frame {i+1}/12", fill=(160, 200, 255))
            frames.append(img)
        frames[0].save(dest, save_all=True, append_images=frames[1:], duration=120, loop=0)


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
        try:
            for line in proc.stdout:
                if is_cancelled():
                    proc.terminate()
                    raise Cancelled()
                if config.WANGP_TIMEOUT_SECONDS and time.monotonic() - started > config.WANGP_TIMEOUT_SECONDS:
                    proc.kill()
                    raise PipelineError(f"WanGP CLI timed out after {config.WANGP_TIMEOUT_SECONDS}s")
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
            raise PipelineError(f"WanGP CLI exited with code {code} (see server logs)")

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

        from shared.api import init  # WanGP's documented API entrypoint

        settings = build_settings(job, input_paths)

        pipeline = self

        class Callbacks:
            def on_status(self, status):
                if status:
                    progress_cb(10, str(status).strip()[:160])

            def on_progress(self, update):
                pct = getattr(update, "progress", 0) or 0
                stage = getattr(update, "status", "") or "Generating"
                progress_cb(max(3, min(97, int(pct))), str(stage)[:160])

            def on_stream(self, line):  # console capture, if used
                m = PROGRESS_RE.search(line or "")
                if m and int(m.group(2)) > 0:
                    progress_cb(max(3, min(97, int(int(m.group(1)) / int(m.group(2)) * 100))), line.strip()[:160])

        session = init(root=Path(root), output_dir=output_dir, callbacks=Callbacks(),
                       cli_args=config.WANGP_CLI_ARGS or None, console_output=False)
        # Fill model defaults so required keys for this model_type exist.
        try:
            defaults = session.get_default_settings(settings.get("model_type", "")) or {}
            merged = {**defaults, **settings}
            settings = merged
        except Exception:
            pass  # defaults are best-effort; our explicit fields still apply

        if is_cancelled():
            raise Cancelled()
        session_job = session.submit_task(settings, callbacks=Callbacks())
        # Poll our cancel flag -> session_job.cancel()
        def watcher():
            while not getattr(session_job, "done", True):
                if is_cancelled():
                    try:
                        session_job.cancel()
                    except Exception:
                        pass
                    return
                time.sleep(0.5)
        t = threading.Thread(target=watcher, daemon=True)
        t.start()

        result = session_job.result()
        if is_cancelled():
            raise Cancelled()
        if not getattr(result, "success", False):
            raise PipelineError("WanGP API task failed (check WanGP logs)")
        outputs = [Path(p) for p in (getattr(result, "generated_files", []) or []) if Path(p).exists()]
        if not outputs:
            raise PipelineError("WanGP API finished but returned no generated_files")
        progress_cb(100, "Done")
        return outputs


_PIPELINES = {"fake": FakePipeline, "cli": CliPipeline, "api": ApiPipeline}


def get_pipeline():
    cls = _PIPELINES.get(config.WANGP_MODE)
    if cls is None:
        raise PipelineError(f"Unknown WANGP_MODE={config.WANGP_MODE!r} (use fake|cli|api)")
    return cls()
