"""Test-only stand-in for the removed procedural "live" pipeline.

The product no longer ships a CPU/procedural pipeline. Tests that need a fast,
GPU-free pipeline that really writes an mp4 (via ffmpeg) use this copy. It is
registered by tests/conftest.py as WANGP_MODE=live, so the product code never
sees it.
"""
from __future__ import annotations

import math
import re
import subprocess
import textwrap
import threading
import time
import zlib
from collections import deque
from pathlib import Path

from app import config
from app.pipeline import VIDEO_EXTS, Cancelled, PipelineError, _ffmpeg_exe


def _even_size(resolution: str, cap: int = 1280) -> tuple[int, int]:
    m = re.match(r"\s*(\d+)x(\d+)\s*$", resolution or "")
    w, h = (int(m.group(1)), int(m.group(2))) if m else (832, 480)
    w = max(64, min(w, cap))
    h = max(64, min(h, cap))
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


class FakeLivePipeline:
    FPS = 24
    MAX_FRAMES = 240

    # -- ffmpeg runner with progress + cancel -------------------------------
    def _run_ffmpeg(self, cmd, progress_cb, is_cancelled, stdin_writer=None,
                    frames_total=None):
        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE if stdin_writer else subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)  # binary: stdin may be raw frames
        started = time.monotonic()
        timeout = float(config.WANGP_TIMEOUT_SECONDS or 0)  # same bound as cli/colab/api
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

        def _tail_text() -> str:
            return " | ".join(list(tail)[-6:])[:800]

        def _kill_and_reap() -> None:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass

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
                if timeout and time.monotonic() - started > timeout:
                    _kill_and_reap()
                    raise PipelineError(f"ffmpeg timed out after {int(timeout)}s: {_tail_text()}")
                time.sleep(0.15)
        except Cancelled:
            # Close stdin FIRST: with the pipe open a rawvideo ffmpeg waits
            # forever for more frames, so terminate+wait would stall 10s.
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
            raise
        except TimeoutError:
            _kill_and_reap()
            raise PipelineError(f"ffmpeg timed out after {int(timeout)}s: {_tail_text()}")
        except BrokenPipeError:
            pass  # ffmpeg died while we were writing; exit code reported below
        finally:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
        th.join(timeout=5)
        if proc.poll() is None:  # broken-pipe path never polled: reap to get the real code
            try:
                proc.wait(timeout=5)
            except Exception:
                _kill_and_reap()
        if proc.returncode != 0:
            raise PipelineError(f"ffmpeg failed (exit {proc.returncode}): {_tail_text()}")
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

        write_started = time.monotonic()
        write_timeout = float(config.WANGP_TIMEOUT_SECONDS or 0)

        def writer(stdin):
            for i in range(frames):
                if is_cancelled():
                    raise Cancelled()
                if write_timeout and time.monotonic() - write_started > write_timeout:
                    raise TimeoutError()  # converted to PipelineError by _run_ffmpeg
                frame = self._render_frame(job.get("prompt", ""), seed_value, i / self.FPS, w, h)
                stdin.write(frame.tobytes())
                progress_cb(min(90, 8 + int(i / frames * 80)), f"Rendering frame {i + 1}/{frames}…")
        self._run_ffmpeg(cmd, progress_cb, is_cancelled, stdin_writer=writer, frames_total=frames)

    # -- main ------------------------------------------------------------------
    def run(self, job, input_paths, output_dir: Path, progress_cb, is_cancelled):
        output_dir.mkdir(parents=True, exist_ok=True)
        mode = job.get("mode", "text_to_video")
        stamp = job["id"][:8]
        progress_cb(4, "Live pipeline: starting ffmpeg…")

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
