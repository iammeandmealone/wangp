"""Video posters: <stem>.jpg beside each finished video.

Extraction is best-effort (never fails a job), cached beside the video,
and exposed through the jobs/showcase APIs so the Gallery, showcase
pages, and share previews can show an instant image. Missing/fake
videos simply have no poster.
"""

import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app import pipeline
from app.main import app


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _ffmpeg_or_skip():
    try:
        return pipeline._ffmpeg_exe()
    except Exception:
        pytest.skip("ffmpeg not available (imageio-ffmpeg)")


def test_extract_poster_real_video(tmp_path):
    exe = _ffmpeg_or_skip()
    video = tmp_path / "clip.mp4"
    gen = subprocess.run(
        [
            exe,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=2:size=320x240:rate=10",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(video),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if gen.returncode != 0 or not video.is_file():
        pytest.skip("ffmpeg lavfi/x264 generation unavailable")

    poster = pipeline.extract_poster(video)
    assert poster is not None
    assert poster == tmp_path / "clip.jpg"
    assert poster.is_file() and poster.stat().st_size > 0
    # Cached: second call returns the same file without re-extraction.
    assert pipeline.extract_poster(video) == poster


def test_extract_poster_missing_and_fake(tmp_path):
    assert pipeline.extract_poster(tmp_path / "nope.mp4") is None
    fake = tmp_path / "fake.mp4"
    fake.write_bytes(b"not a real video" * 512)  # >4KiB: ffmpeg will refuse
    assert pipeline.extract_poster(fake) is None
    assert not (tmp_path / "fake.jpg").exists()
    # Non-video files are ignored outright.
    notes = tmp_path / "notes.txt"
    notes.write_bytes(b"x" * 8192)
    assert pipeline.extract_poster(notes) is None


def _register(client, tag):
    email = f"{tag}-{uuid.uuid4().hex[:8]}@example.com"
    r = client.post(
        "/api/auth/register", json={"email": email, "password": "password123"}
    )
    assert r.status_code == 201, r.text
    return r.json()["user"], r.json()["token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _job_with_poster(user_id, with_poster=True):
    job = db.create_job(prompt="poster job", mode="text_to_video", user_id=user_id)
    out_dir = db.job_output_dir(job["id"])
    out_dir.mkdir(parents=True, exist_ok=True)
    clip = out_dir / "clip.mp4"
    clip.write_bytes(b"fake-mp4-bytes")
    if with_poster:
        (out_dir / "clip.jpg").write_bytes(b"fake-jpeg-bytes")
    db.update_job(job["id"], outputs=[str(clip)], status="succeeded")
    return db.get_job(job["id"])


def test_posters_exposed_by_apis(client):
    user, token = _register(client, "poster-api")
    with_poster = _job_with_poster(user["id"], with_poster=True)
    without = _job_with_poster(user["id"], with_poster=False)
    db.set_job_public(with_poster["id"], True)
    db.set_job_public(without["id"], True)

    jobs = {
        j["id"]: j for j in client.get("/api/jobs", headers=_auth(token)).json()["jobs"]
    }
    assert jobs[with_poster["id"]].get("posters") == {"clip.mp4": "clip.jpg"}
    assert jobs[without["id"]].get("posters") == {}

    pub = client.get(f"/api/public/jobs/{with_poster['id']}").json()
    assert pub["poster"] == "clip.jpg"
    pub_none = client.get(f"/api/public/jobs/{without['id']}").json()
    assert pub_none["poster"] is None


def test_share_meta_includes_poster_image(client):
    if not (ROOT / "frontend" / "dist" / "index.html").exists():
        pytest.skip("frontend/dist not built; run npm run build")
    user, _token = _register(client, "poster-og")
    job = _job_with_poster(user["id"], with_poster=True)
    db.set_job_public(job["id"], True)
    html = client.get(f"/s/{job['id']}").text
    assert f"/api/public/jobs/{job['id']}/files/clip.jpg" in html
    assert 'property="og:image"' in html
    assert '"thumbnailUrl"' in html  # JSON-LD poster
