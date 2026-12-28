"""Live pipeline tests: REAL ffmpeg-rendered/transformed video, no GPU.

Unlike fake mode (which copies the upload), live mode must produce a brand
new mp4 — text-to-video renders frames, recreate applies real filters.
These tests monkeypatch WANGP_MODE=live (the worker reads it at run time).
"""
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "fake")  # other tests; live patched per-test below
os.environ.setdefault("DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app import config  # noqa: E402
from app.main import app  # noqa: E402
from app.pipeline import recreate_filters  # noqa: E402


@pytest.fixture(autouse=True)
def live_mode(monkeypatch):
    monkeypatch.setattr(config, "WANGP_MODE", "live")


def wait_for(client, job_id, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"succeeded", "failed", "cancelled"}:
            return job
        time.sleep(0.3)
    raise AssertionError("job did not finish")


def is_mp4(data: bytes) -> bool:
    return len(data) > 512 and data[4:8] == b"ftyp"


def test_recreate_filters_keywords():
    assert "hue=s=0" in recreate_filters("make it black and white")
    assert "hflip" in recreate_filters("mirror the video")
    assert "setpts=2.0*PTS" in recreate_filters("slow motion please")
    assert "scale=720:1280" in recreate_filters("make it vertical for reels")
    assert "saturation=1.70" in recreate_filters("neon cyberpunk night")
    assert recreate_filters("anything else").endswith("format=yuv420p")


def test_live_text_to_video_renders_real_mp4():
    with TestClient(app) as client:
        r = client.post("/api/jobs", data={
            "mode": "text_to_video", "prompt": "a robot learning to surf",
            "resolution": "640x360", "video_length": 24,
        })
        assert r.status_code == 201, r.text
        job = wait_for(client, r.json()["id"])
        assert job["status"] == "succeeded", job
        name = job["output_names"][0]
        assert name.endswith(".mp4"), name
        data = client.get(f"/api/jobs/{job['id']}/files/{name}").content
        assert is_mp4(data), f"not a real mp4 ({len(data)} bytes)"


def test_live_recreate_actually_transforms_video():
    import imageio_ffmpeg
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    src = Path(__file__).resolve().parent / "data" / "live_fixture_red.mp4"
    src.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([exe, "-y", "-f", "lavfi", "-i", "color=c=red:s=320x240:d=1:r=12",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)], check=True,
                   capture_output=True)
    original = src.read_bytes()
    with TestClient(app) as client:
        r = client.post("/api/jobs", data={
            "mode": "video_recreate", "prompt": "turn it black and white monochrome",
        }, files=[("files", (src.name, original, "video/mp4"))])
        assert r.status_code == 201, r.text
        job = wait_for(client, r.json()["id"])
        assert job["status"] == "succeeded", job
        out = client.get(f"/api/jobs/{job['id']}/files/{job['output_names'][0]}").content
        assert is_mp4(out)
        assert out != original  # transformed, NOT a copy (fake mode would copy)


def test_live_image_to_video_and_text_to_image():
    from PIL import Image
    img_path = Path(__file__).resolve().parent / "data" / "live_fixture.png"
    img_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (320, 240), (40, 90, 160)).save(img_path)
    with TestClient(app) as client:
        r = client.post("/api/jobs", data={
            "mode": "image_to_video", "prompt": "slow zoom in", "video_length": 24,
        }, files=[("files", ("pic.png", img_path.read_bytes(), "image/png"))])
        assert r.status_code == 201, r.text
        job = wait_for(client, r.json()["id"])
        assert job["status"] == "succeeded", job
        data = client.get(f"/api/jobs/{job['id']}/files/{job['output_names'][0]}").content
        assert is_mp4(data)

        r2 = client.post("/api/jobs", data={"mode": "text_to_image", "prompt": "a lighthouse"})
        job2 = wait_for(client, r2.json()["id"])
        assert job2["status"] == "succeeded" and job2["output_names"][0].endswith(".png"), job2
