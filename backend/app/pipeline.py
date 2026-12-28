"""Pipeline adapters — one interface, three backends.

Every adapter implements:
    run(job, input_paths, output_dir, progress_cb, is_cancelled) -> list[Path]

progress_cb(pct:int, stage:str) updates the website job row.
is_cancelled() -> bool lets the worker stop a run.

1) LivePipeline — REAL CPU processing with ffmpeg (no GPU): renders animated
   video from a prompt, animates a still image (zoompan), and really
   transforms a reference video (colour grade / B&W / sepia / mirror / speed /
   vertical crop...) into a NEW mp4. Works live anywhere. Not AI diffusion —
   for AI models use cli/api below.
2) FakePipeline — simulates denoising, copies an uploaded video or renders a
   text GIF (Pillow) as output. Fast CI/demo stub, kept for tests.
3) CliPipeline  — the documented headless path:
       python wgp.py --process settings.json --output-dir OUT
   We build the settings.json WanGP's "Export Settings" button produces,
   stream stdout, parse "[step/total]" progress, handle cancel/timeout.
4) ApiPipeline  — the documented in-process path:
       from shared.api import init
       session = init(root=WanGP_ROOT, output_dir=...)
       job = session.submit_task(settings, callbacks=...)
       result = job.result()   # result.success, result.generated_files
   Required when WanGP is *not* run as a subprocess (plugins, embedding).
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import zlib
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


# --------------------------------------------------------------------------- #
# Live pipeline: REAL cpu video processing with ffmpeg (no GPU, no fake copy).
# - text_to_video : procedurally renders an animated mp4 from the prompt
# - text_to_image : renders a real PNG from the prompt
# - image_to_video: animates a still image (zoompan + fades) into mp4
# - video_recreate: really transforms the reference video with ffmpeg filters
#   chosen from prompt keywords into a NEW mp4 (audio kept when present)
# This is classical processing, NOT AI diffusion — for WanGP AI models use
# WANGP_MODE=cli|api on a GPU machine. Live mode lets the site genuinely
# generate/transform video anywhere, right now.
# --------------------------------------------------------------------------- #
def _ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # pragma: no cover
        raise PipelineError("Live pipeline needs imageio-ffmpeg: pip install 'imageio[ffmpeg]'") from exc


def _even_size(resolution: str, cap: int = 1280) -> tuple[int, int]:
    m = re.match(r"\s*(\d+)x(\d+)\s*$", resolution or "")
    w, h = (int(m.group(1)), int(m.group(2))) if m else (832, 480)
    w = max(64, min(w, cap)); h = max(64, min(h, cap))
    return w - (w % 2), h - (h % 2)


def recreate_filters(prompt: str) -> str:
    """Map prompt keywords -> an ffmpeg filter chain for video_recreate."""
    p = (prompt or "").lower()
    chain: list[str] = []
    if _slow := any(k in p for k in ("slow motion", "slow-motion", "slowmo", "slow mo")):
        chain.append("setpts=2.0*PTS")
    elif any(k in p for k in ("timelapse", "time-lapse", "speed up", "fast motion", "fast-forward")):
        chain.append("setpts=0.5*PTS")
    if any(k in p for k in ("mirror", "flip horizontal", "flipped")):
        chain.append("hflip")
    if any(k in p for k in ("upside down", "flip vertical")):
        chain.append("vflip")
    if any(k in p for k in ("black and white", "black & white", "monochrome", "grayscale", "greyscale")):
        chain += ["hue=s=0", "eq=contrast=1.15:saturation=0"]
    elif any(k in p for k in ("sepia", "vintage", "old film", "retro film")):
        chain += ["colorchannelmixer=rr=0.393:rg=0.769:rb=0.189:gr=0.349:gg=0.686:gb=0.168:br=0.272:bg=0.534:bb=0.131",
                  "noise=alls=10:allf=t", "vignette=PI/5"]
    elif any(k in p for k in ("neon", "cyberpunk", "night", "moody night")):
        chain += ["eq=contrast=1.30:saturation=1.70:brightness=-0.08", "hue=h=12",
                  "noise=alls=8:allf=t+u", "vignette=PI/4"]
    elif any(k in p for k in ("bright", "sunny", "daylight")):
        chain += ["eq=brightness=0.15:saturation=1.25:contrast=1.05"]
    elif any(k in p for k in ("dark", "moody", "dramatic")):
        chain += ["eq=brightness=-0.12:contrast=1.20:saturation=0.80", "vignette=PI/4"]
    else:
        chain += ["eq=contrast=1.08:saturation=1.20"]  # enhanced default grade
    if any(k in p for k in ("dreamy", "soft glow", "blur")):
        chain.append("gblur=sigma=1.5")
    if any(k in p for k in ("sharpen", "more detail", "crisp", "enhance")):
        chain.append("unsharp=5:5:1.2")
    if any(k in p for k in ("vertical", "9:16", "reel", "shorts", "portrait")):
        chain += ["crop='min(iw,ih*9/16)':ih", "scale=720:1280"]
    chain.append("format=yuv420p")
    return ",".join(chain)


_TIME_RE = re.compile(r"time=(\d+):(\d+):([\d.]+)")
_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):([\d.]+)")
_FRAME_RE = re.compile(r"frame=\s*(\d+)")


class LivePipeline:
    FPS = 24
    MAX_FRAMES = 240

    # -- ffmpeg runner with progress + cancel -------------------------------
    def _run_ffmpeg(self, cmd, progress_cb, is_cancelled, stdin_writer=None,
                    frames_total=None):
        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE if stdin_writer else subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)  # binary: stdin may be raw frames
        tail: deque[str] = deque(maxlen=25)
        state = {"duration": None, "pct": 5}

        def reader():
            assert proc.stderr is not None
            for raw_line in proc.stderr:
                line = raw_line.decode(errors="ignore") if isinstance(raw_line, bytes) else raw_line
                tail.append(line.rstrip())
                m = _DUR_RE.search(line)
                if m and state["duration"] is None:
                    state["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                pct = None
                tm = _TIME_RE.search(line)
                if tm and state["duration"]:
                    t = int(tm.group(1)) * 3600 + int(tm.group(2)) * 60 + float(tm.group(3))
                    pct = int(t / state["duration"] * 90) + 5
                elif frames_total:
                    fm = _FRAME_RE.search(line)
                    if fm:
                        pct = int(int(fm.group(1)) / frames_total * 90) + 5
                if pct is not None and pct > state["pct"]:
                    state["pct"] = min(pct, 97)
                    progress_cb(state["pct"], "Processing (ffmpeg)…")

        th = threading.Thread(target=reader, daemon=True)
        th.start()
        try:
            if stdin_writer:
                stdin_writer(proc.stdin)
                proc.stdin.close()  # EOF: ffmpeg must see end-of-input or it waits forever
            while proc.poll() is None:
                if is_cancelled():
                    proc.terminate()
                    raise Cancelled()
                time.sleep(0.15)
        except Cancelled:
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
            raise
        except BrokenPipeError:
            pass
        finally:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
        th.join(timeout=5)
        if proc.returncode != 0:
            raise PipelineError(f"ffmpeg failed (exit {proc.returncode}): {' | '.join(list(tail)[-3:])[:600]}")
        return proc.returncode

    # -- frame rendering (text->video / text->image) -------------------------
    @staticmethod
    def _seed_colors(prompt: str, seed: int) -> int:
        return zlib.crc32(f"{prompt}|{seed}".encode()) & 0xFFFFFFFF

    def _render_frame(self, prompt, seed_value, t, w, h):
        from PIL import Image, ImageDraw
        rng = __import__("random").Random(seed_value)
        hues = [(rng.randint(30, 90), rng.randint(40, 110), rng.randint(90, 180)),
                (rng.randint(120, 200), rng.randint(60, 120), rng.randint(140, 220))]
        img = Image.new("RGB", (w, h))
        d = ImageDraw.Draw(img)
        shift = int(40 * math.sin(t * 0.7))
        for y in range(0, h, 8):  # animated vertical gradient
            f = y / max(h, 1)
            c = tuple(max(0, min(255, int(a + (b - a) * f) + shift // 4)) for a, b in zip(hues[0], hues[1]))
            d.rectangle([0, y, w, min(y + 8, h)], fill=c)
        # stars
        for _i in range(26):
            x, y = rng.uniform(0, w), rng.uniform(0, h * 0.55)
            r = 1 + (1 if math.sin(t * 2 + _i) > 0 else 0)
            d.ellipse([x, y, x + r * 2, y + r * 2], fill=(255, 255, 220))
        # moving sun/moon + bouncing balls (positions seeded by prompt)
        sx = w * (0.25 + 0.5 * (0.5 + 0.5 * math.sin(t * 0.5)))
        sy = h * 0.32 + 24 * math.sin(t * 1.3)
        d.ellipse([sx - 34, sy - 34, sx + 34, sy + 34], fill=(255, 196, 66))
        for i in range(4):
            r = 10 + i * 5
            x = w * (0.12 + 0.19 * i) + 36 * math.sin(t * (0.9 + i * 0.31) + i * 1.7)
            y = h * 0.68 + 26 * abs(math.sin(t * (1.4 + i * 0.4) + i))
            col = [(255, 110, 90), (90, 200, 255), (140, 255, 160), (255, 220, 90)][i]
            d.ellipse([x - r, y - r, x + r, y + r], fill=col)
        # ground + prompt caption
        d.rectangle([0, int(h * 0.84), w, h], fill=(12, 14, 26))
        label = "\n".join(textwrap.wrap(prompt or "generated video", width=max(24, w // 22)))[:3]
        for dx, dy, col in ((2, 2, (0, 0, 0)), (0, 0, (255, 255, 255))):
            d.multiline_text((14 + dx, h - 52 + dy), label, fill=col)
        return img

    def _text_to_video(self, job, dest, progress_cb, is_cancelled):
        w, h = _even_size(job.get("resolution", "832x480"))
        frames = max(1, min(int(job.get("video_length") or 81), self.MAX_FRAMES))
        seed_value = self._seed_colors(job.get("prompt", ""), int(job.get("seed") if job.get("seed") is not None else -1))
        progress_cb(8, f"Rendering {frames} real frames at {w}x{h}…")
        cmd = [_ffmpeg_exe(), "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
               "-r", str(self.FPS), "-i", "-", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-preset", "veryfast", "-crf", "20", str(dest)]

        def writer(stdin):
            for i in range(frames):
                if is_cancelled():
                    raise Cancelled()
                frame = self._render_frame(job.get("prompt", ""), seed_value, i / self.FPS, w, h)
                stdin.write(frame.tobytes())
                progress_cb(min(90, 8 + int(i / frames * 80)), f"Rendering frame {i + 1}/{frames}…")
        self._run_ffmpeg(cmd, progress_cb, is_cancelled, stdin_writer=writer, frames_total=frames)

    def _text_to_image(self, job, dest):
        w, h = _even_size(job.get("resolution", "832x480"), cap=1024)
        seed_value = self._seed_colors(job.get("prompt", ""), int(job.get("seed") if job.get("seed") is not None else -1))
        img = self._render_frame(job.get("prompt", ""), seed_value, 1.2, w, h)
        img.save(dest)

    # -- main ------------------------------------------------------------------
    def run(self, job, input_paths, output_dir: Path, progress_cb, is_cancelled):
        output_dir.mkdir(parents=True, exist_ok=True)
        mode = job.get("mode", "text_to_video")
        stamp = job["id"][:8]
        progress_cb(4, "Live pipeline: starting ffmpeg…")

        if mode == "text_to_image":
            dest = output_dir / f"generated_live_{stamp}.png"
            progress_cb(30, "Rendering image (live)…")
            if is_cancelled():
                raise Cancelled()
            self._text_to_image(job, dest)
            progress_cb(100, "Done (live pipeline)")
            return [dest]

        if mode == "image_to_video":
            images = [p for p in input_paths if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}]
            if not images:
                raise PipelineError("Live image_to_video needs an uploaded image")
            w, h = _even_size(job.get("resolution", "832x480"))
            frames = max(1, min(int(job.get("video_length") or 81), self.MAX_FRAMES))
            dur = frames / self.FPS
            dest = output_dir / f"animated_live_{stamp}.mp4"
            vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                  f"zoompan=z='min(zoom+0.0012,1.45)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                  f":d={frames}:fps={self.FPS}:s={w}x{h},"
                  f"fade=t=in:st=0:d=0.5,fade=t=out:st={max(dur - 0.5, 0)}:d=0.5,format=yuv420p")
            cmd = [_ffmpeg_exe(), "-y", "-i", str(images[0]), "-vf", vf, "-c:v", "libx264",
                   "-preset", "veryfast", "-crf", "20", str(dest)]
            self._run_ffmpeg(cmd, progress_cb, is_cancelled, frames_total=frames)
            progress_cb(100, "Done (live pipeline)")
            return [dest]

        if mode == "video_recreate":
            videos = [p for p in input_paths if p.suffix.lower() in VIDEO_EXTS - {".gif"}]
            if not videos:
                raise PipelineError("Live video_recreate needs an uploaded reference video")
            dest = output_dir / f"recreated_live_{stamp}.mp4"
            vf = recreate_filters(job.get("prompt", ""))
            progress_cb(10, f"Transforming video (live filters: {vf[:60]}…)")
            cmd = [_ffmpeg_exe(), "-y", "-i", str(videos[0]), "-vf", vf,
                   "-map", "0:v:0", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast",
                   "-crf", "19", "-c:a", "aac", str(dest)]
            self._run_ffmpeg(cmd, progress_cb, is_cancelled)
            progress_cb(100, "Done (live pipeline)")
            return [dest]

        # text_to_video (default)
        dest = output_dir / f"generated_live_{stamp}.mp4"
        self._text_to_video(job, dest, progress_cb, is_cancelled)
        progress_cb(100, "Done (live pipeline)")
        return [dest]


_PIPELINES = {"fake": FakePipeline, "live": LivePipeline, "cli": CliPipeline, "api": ApiPipeline}


def get_pipeline():
    cls = _PIPELINES.get(config.WANGP_MODE)
    if cls is None:
        raise PipelineError(f"Unknown WANGP_MODE={config.WANGP_MODE!r} (use fake|live|cli|api)")
    return cls()
