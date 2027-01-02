"""Antwan Native — our own video model, trained from scratch in-process.

No downloaded weights, no GPU, no upstream engine: everything below is
code in this repository. The world is deliberately tiny (one soft-edged
block bouncing in a 16x16 box — the same world family as
experiments/procedural_model), but the pipeline is a real learned model:

1. Perception: the block's sub-pixel center from coverage-weighted
   centroids of the last frames (velocity over 2 steps + last step).
2. Dynamics: ridge regression on state features (position, velocities,
   wall-proximity interactions) fitted from scratch on 600 in-code
   clips — deterministic (fixed training seed), ~0.5s on CPU, cached
   per process.
3. Rollout: seed frames come from the world generator (exact physics
   for the first frames), then the learned dynamics take over. Phase
   drift vs. ground truth accumulates over long rollouts — v1 is an
   honest experimental model, not a WanGP competitor.

Frames are coverage maps in [0, 1]; render_mp4() colorizes (brand
accent block on dark) and upscales with ffmpeg. Deterministic: same
seed -> same frames, always.
"""

from __future__ import annotations

import hashlib
import threading

import numpy as np

SIZE = 16  # world is SIZE x SIZE grayscale coverage frames
BLOCK = 4  # the block is BLOCK x BLOCK
LIMIT = SIZE - BLOCK  # top-left range is [0, LIMIT]
VEL_WINDOW = 2  # velocity estimated over this many transitions (plus last-step)
TRAIN_CLIPS = 600
TRAIN_SEED = 0
RIDGE_ALPHA = 1e-4

_BG = np.array([23, 23, 23], dtype=np.float32)  # #171717 studio ink
_FG = np.array([255, 46, 99], dtype=np.float32)  # brand accent pink

_lock = threading.Lock()
_weights: np.ndarray | None = None


# --------------------------------------------------------------------------- #
# The world (training data is generated, never downloaded)
# --------------------------------------------------------------------------- #
def render_block(top_left_x: float, top_left_y: float) -> np.ndarray:
    """Coverage frame of the block at fractional top-left position."""
    frame = np.zeros((SIZE, SIZE), dtype=np.float64)
    for py in range(SIZE):
        cov_y = min(top_left_y + BLOCK, py + 1) - max(top_left_y, py)
        if cov_y <= 0:
            continue
        for px in range(SIZE):
            cov_x = min(top_left_x + BLOCK, px + 1) - max(top_left_x, px)
            if cov_x > 0:
                frame[py, px] = cov_x * cov_y
    return frame


def make_clip(rng: np.random.Generator, frames: int = 12) -> np.ndarray:
    """One ground-truth clip: block drifts with fixed velocity, bounces."""
    x, y = rng.uniform(0, LIMIT, size=2)
    vx, vy = rng.choice([-1.0, 1.0]) * rng.uniform(0.5, 1.5, size=2)
    clip = []
    for _ in range(frames):
        clip.append(render_block(float(x), float(y)))
        x += vx
        y += vy
        if x < 0 or x > LIMIT:
            vx, x = -vx, float(np.clip(x, 0, LIMIT))
        if y < 0 or y > LIMIT:
            vy, y = -vy, float(np.clip(y, 0, LIMIT))
    return np.array(clip)


def _centroid(frame: np.ndarray) -> tuple[float, float]:
    total = float(frame.sum()) or 1.0
    ys, xs = np.mgrid[0:SIZE, 0:SIZE]
    return float((xs * frame).sum() / total), float((ys * frame).sum() / total)


def _states_of(clip: np.ndarray):
    """(state rows, per-frame centers) — state = center + velocities."""
    cents = np.array([_centroid(f) for f in clip])
    rows = []
    for t in range(VEL_WINDOW, len(clip)):
        vel = (cents[t] - cents[t - VEL_WINDOW]) / VEL_WINDOW
        last = cents[t] - cents[t - 1]
        rows.append(
            np.array([cents[t, 0], cents[t, 1], vel[0], vel[1], last[0], last[1]])
        )
    return rows, cents


def _features(state: np.ndarray) -> np.ndarray:
    x, y, vx, vy, ux, uy = state
    return np.array(
        [
            1.0,
            x,
            y,
            vx,
            vy,
            ux,
            uy,
            vx * (1.0 if x <= 2.5 else 0.0),
            vx * (1.0 if x >= 13.5 else 0.0),
            vy * (1.0 if y <= 2.5 else 0.0),
            vy * (1.0 if y >= 13.5 else 0.0),
            vx * max(0.0, 2.5 - x),
            vx * max(0.0, x - 13.5),
            vy * max(0.0, 2.5 - y),
            vy * max(0.0, y - 13.5),
        ]
    )


# --------------------------------------------------------------------------- #
# Training (from scratch, deterministic, cached per process)
# --------------------------------------------------------------------------- #
def train_model() -> np.ndarray:
    """Fit the dynamics ridge on TRAIN_CLIPS synthetic clips (seeded)."""
    global _weights
    with _lock:
        if _weights is not None:
            return _weights
        rng = np.random.default_rng(TRAIN_SEED)
        X, Y = [], []
        for _ in range(TRAIN_CLIPS):
            rows, _cents = _states_of(make_clip(rng))
            for a, b in zip(rows[:-1], rows[1:]):
                X.append(_features(a))
                Y.append(b)
        X = np.array(X)
        Y = np.array(Y)
        A = X.T @ X + RIDGE_ALPHA * np.eye(X.shape[1])
        _weights = np.linalg.solve(A, X.T @ Y)
        return _weights


def seed_for_prompt(prompt: str) -> int:
    """Stable seed derived from a prompt (same text -> same clip)."""
    digest = hashlib.sha256((prompt or "").encode("utf-8")).digest()
    return int.from_bytes(digest[:8]) % (2**31)


# --------------------------------------------------------------------------- #
# Generation: exact seed frames, then learned rollout
# --------------------------------------------------------------------------- #
def generate_frames(
    seed: int,
    n_frames: int,
    progress_cb=None,
    is_cancelled=None,
) -> np.ndarray:
    """Generate n_frames coverage frames for a seed. Progress 0..100:
    training occupies the first slice, rollout the rest."""
    n_frames = max(1, int(n_frames))
    if progress_cb:
        progress_cb(2)
    weights = train_model()
    if progress_cb:
        progress_cb(15)
    rng = np.random.default_rng(int(seed) % (2**32))
    seed_clip = make_clip(rng, frames=max(VEL_WINDOW + 2, min(6, n_frames)))
    frames = [f.copy() for f in seed_clip[:n_frames]]
    if n_frames <= len(frames):
        return np.array(frames[:n_frames])
    _rows, cents = _states_of(seed_clip)
    history = [tuple(map(float, c)) for c in cents]
    while len(frames) < n_frames:
        if is_cancelled is not None and is_cancelled():
            raise RuntimeError("cancelled")
        center = np.array(history[-1])
        vel = (center - np.array(history[-1 - VEL_WINDOW])) / VEL_WINDOW
        last = center - np.array(history[-2])
        state = np.array([center[0], center[1], vel[0], vel[1], last[0], last[1]])
        nxt = _features(state) @ weights
        history.append((float(nxt[0]), float(nxt[1])))
        top_left_x = float(np.clip(nxt[0] - BLOCK / 2, 0, LIMIT))
        top_left_y = float(np.clip(nxt[1] - BLOCK / 2, 0, LIMIT))
        frames.append(render_block(top_left_x, top_left_y))
        if progress_cb:
            progress_cb(15 + int(85 * len(frames) / n_frames))
    return np.array(frames[:n_frames])


# --------------------------------------------------------------------------- #
# Rendering to mp4 (colorize + upscale via ffmpeg, like other adapters)
# --------------------------------------------------------------------------- #
def render_mp4(frames: np.ndarray, out_path, width: int, height: int, fps: int = 12) -> None:
    """Colorize coverage frames and encode an upscaled mp4 at out_path."""
    from pathlib import Path

    from .pipeline import PipelineError, _ffmpeg_exe

    frames = np.clip(np.asarray(frames, dtype=np.float32), 0.0, 1.0)
    rgb = (_BG + (frames[..., None] * (_FG - _BG))).astype(np.uint8)
    out = Path(out_path)
    cmd = [
        _ffmpeg_exe(),
        "-y",
        "-f", "rawvideo",
        "-pix_fmt", "rgb24",
        "-s", f"{SIZE}x{SIZE}",
        "-r", str(fps),
        "-i", "pipe:0",
        "-vf", f"scale={width}:{height}:flags=bicubic",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(out),
    ]
    import subprocess

    proc = subprocess.run(
        cmd, input=rgb.tobytes(), capture_output=True, timeout=300
    )
    if proc.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        tail = proc.stderr.decode("utf-8", "replace")[-400:]
        raise PipelineError(f"Antwan Native render failed: {tail}")
