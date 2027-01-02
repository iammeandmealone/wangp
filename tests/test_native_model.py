"""Antwan Native: our own from-scratch model (backend/app/native_model.py).

Trained in-code on synthetic clips (no weights file, no GPU), selected
per job via model_type=antwan_native_v1 regardless of WANGP_MODE.
Deterministic per seed; rollout frames must stay alive (no vanishing
or frozen block) and beat the copy-last-frame baseline one-step.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import numpy as np
import pytest
from fastapi.testclient import TestClient

import app.native_model as nm
from app import pipeline
from app.main import app
from app.models_catalog import NATIVE_MODEL_TYPE, find_model


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def test_frames_deterministic_and_alive():
    a = nm.generate_frames(42, 24)
    b = nm.generate_frames(42, 24)
    assert a.shape == (24, nm.SIZE, nm.SIZE)
    assert np.array_equal(a, b)  # same seed -> identical frames
    assert float(a.min()) >= 0.0 and float(a.max()) <= 1.0
    # The block is present and solid in every frame (coverage peaks at 1).
    assert all(float(f.max()) > 0.99 for f in a)
    # Motion is real: frames keep changing instead of freezing/vanishing.
    distinct = len({f.tobytes() for f in a})
    assert distinct >= 20


def test_seed_ranges_differ():
    a = nm.generate_frames(1, 12)
    b = nm.generate_frames(2, 12)
    assert not np.array_equal(a, b)


def test_prompt_seed_is_stable():
    assert nm.seed_for_prompt("a bouncing cat") == nm.seed_for_prompt(
        "a bouncing cat"
    )
    assert nm.seed_for_prompt("a bouncing cat") != nm.seed_for_prompt("a dog")


def test_model_beats_copy_last_frame_baseline():
    weights = nm.train_model()
    rng = np.random.default_rng(99)
    model_err, base_err, n = 0.0, 0.0, 0
    for _ in range(30):
        clip = nm.make_clip(rng, frames=12)
        rows, cents = nm._states_of(clip)
        for t in range(nm.VEL_WINDOW, len(clip) - 1):
            state = rows[t - nm.VEL_WINDOW]
            nxt = nm._features(state) @ weights
            pred = nm.render_block(
                float(np.clip(nxt[0] - 2, 0, nm.LIMIT)),
                float(np.clip(nxt[1] - 2, 0, nm.LIMIT)),
            )
            model_err += float(np.mean((pred - clip[t + 1]) ** 2))
            base_err += float(np.mean((clip[t] - clip[t + 1]) ** 2))
            n += 1
    assert n > 0
    assert model_err < 0.5 * base_err  # comfortably beats copy-last-frame


def test_catalog_lists_ours(client):
    entry = find_model(NATIVE_MODEL_TYPE)
    assert entry is not None
    assert entry["name"].startswith("Antwan Native v1 — OUR")
    r = client.get("/api/models")
    ids = {m["model_type"] for m in r.json()["models"]}
    assert NATIVE_MODEL_TYPE in ids


def test_pipeline_routing():
    native = pipeline.get_pipeline({"model_type": NATIVE_MODEL_TYPE})
    assert isinstance(native, pipeline.NativePipeline)
    other = pipeline.get_pipeline({"model_type": "t2v_2_2"})
    assert not isinstance(other, pipeline.NativePipeline)
    assert not isinstance(pipeline.get_pipeline(), pipeline.NativePipeline)


def _wait_for(client, job_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job.get("status") in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} never finished")


def test_native_job_end_to_end(client):
    try:
        pipeline._ffmpeg_exe()
    except Exception:
        pytest.skip("ffmpeg not available (imageio-ffmpeg)")
    r = client.post(
        "/api/jobs",
        data={
            "mode": "text_to_video",
            "prompt": "our own model, first clip",
            "model_type": NATIVE_MODEL_TYPE,
            "video_length": 24,
            "resolution": "320x240",
        },
    )
    assert r.status_code == 201, r.text
    job = _wait_for(client, r.json()["id"])
    assert job["status"] == "succeeded", job
    assert len(job["output_names"]) == 1
    assert job["output_names"][0].startswith("antwan_native_")
    # Worker extracted a poster beside the video (same every-job flow).
    poster = job.get("posters", {}).get(job["output_names"][0])
    assert poster and poster.endswith(".jpg")
    f = client.get(f"/api/jobs/{job['id']}/files/{poster}")
    assert f.status_code == 200 and len(f.content) > 0

    # Shared publicly, it carries our model's friendly name + poster.
    s = client.post(f"/api/jobs/{job['id']}/share", json={"public": True})
    assert s.status_code == 200, s.text
    pub = client.get(f"/api/public/jobs/{job['id']}").json()
    assert pub["model_name"] == "Antwan Native v1"
    assert pub["poster"] == poster
