"""The procedural-clip experiment must stay reproducible and beat its baseline."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments" / "procedural_model"))
import model as pm  # noqa: E402


def test_clips_are_deterministic_and_binary():
    a = pm.make_dataset(3, seed=7)
    b = pm.make_dataset(3, seed=7)
    assert np.array_equal(a, b)
    assert set(np.unique(a)) <= {0.0, 1.0}
    assert a.shape == (3, 12, pm.SIZE, pm.SIZE)


def test_model_beats_copy_last_frame_baseline():
    r = pm.evaluate()
    assert r["model_mse"] < r["baseline_mse"]
    assert r["improvement"] > 0.2
