"""A small next-frame model trained only on procedural clips (numpy, CPU, no GPU).

The clips are generated from rules (a square moving with a fixed velocity and
bouncing off the walls), so the ground truth is exact. The model is a ridge
regression from a frame to the next frame. It is compared against the baseline
"next frame = this frame" so the result is easy to read.
"""
from __future__ import annotations

import numpy as np

SIZE = 16          # frames are SIZE x SIZE grayscale, values in [0, 1]
SQUARE = 4         # side of the moving square


def make_clip(rng: np.random.Generator, frames: int = 12) -> np.ndarray:
    """One procedural clip, shape (frames, SIZE, SIZE)."""
    x, y = rng.uniform(0, SIZE - SQUARE, size=2)
    vx, vy = rng.choice([-1.0, 1.0]) * rng.uniform(0.5, 1.5, size=2)
    clip = np.zeros((frames, SIZE, SIZE))
    limit = SIZE - SQUARE
    for t in range(frames):
        xi, yi = int(round(x)), int(round(y))
        clip[t, yi:yi + SQUARE, xi:xi + SQUARE] = 1.0
        x, y = x + vx, y + vy
        if x < 0 or x > limit:
            vx, x = -vx, float(np.clip(x, 0, limit))
        if y < 0 or y > limit:
            vy, y = -vy, float(np.clip(y, 0, limit))
    return clip


def make_dataset(n_clips: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return np.stack([make_clip(rng) for _ in range(n_clips)])


def pairs(clips: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(current frame, next frame) pairs, flattened."""
    cur = clips[:, :-1].reshape(-1, SIZE * SIZE)
    nxt = clips[:, 1:].reshape(-1, SIZE * SIZE)
    return cur, nxt


class RidgeNextFrame:
    def __init__(self, alpha: float = 1e-2):
        self.alpha = alpha
        self.W: np.ndarray | None = None

    def fit(self, X: np.ndarray, Y: np.ndarray) -> "RidgeNextFrame":
        Xb = np.hstack([X, np.ones((len(X), 1))])
        A = Xb.T @ Xb + self.alpha * np.eye(Xb.shape[1])
        self.W = np.linalg.solve(A, Xb.T @ Y)
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        assert self.W is not None, "fit first"
        return np.hstack([X, np.ones((len(X), 1))]) @ self.W


def evaluate(seed_train: int = 0, seed_test: int = 1, n_train: int = 300, n_test: int = 60) -> dict:
    X, Y = pairs(make_dataset(n_train, seed_train))
    Xt, Yt = pairs(make_dataset(n_test, seed_test))
    model = RidgeNextFrame().fit(X, Y)
    model_mse = float(np.mean((model.predict(Xt) - Yt) ** 2))
    baseline_mse = float(np.mean((Xt - Yt) ** 2))  # "next frame = this frame"
    return {"model_mse": model_mse, "baseline_mse": baseline_mse,
            "improvement": 1 - model_mse / baseline_mse}


if __name__ == "__main__":
    r = evaluate()
    print(f"baseline MSE {r['baseline_mse']:.5f}")
    print(f"model    MSE {r['model_mse']:.5f}")
    print(f"improvement {r['improvement']:.1%}")
