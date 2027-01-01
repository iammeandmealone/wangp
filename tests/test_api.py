"""End-to-end API tests with the real live pipeline (ffmpeg, no GPU needed).

Run: pip install -r backend/requirements-dev.txt
     python -m pytest tests/ -q
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402


_TINY_MP4: bytes | None = None


def test_health_echoes_sanitized_instance_id():
    with TestClient(app) as client:
        r = client.get("/api/health", headers={"X-Instance-Id": "studio-alpha!!"})
        assert r.status_code == 200
        assert r.json()["instance_id"] == "studio-alpha"
        r2 = client.get("/api/health")
        assert r2.status_code == 200
        assert r2.json()["instance_id"] == "default"


def _tiny_mp4() -> bytes:
    """A real 0.5s mp4 generated with ffmpeg (live pipeline needs real media)."""
    global _TINY_MP4
    if _TINY_MP4 is None:
        import subprocess
        import tempfile
        from imageio_ffmpeg import get_ffmpeg_exe

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ref.mp4"
            subprocess.run(
                [
                    get_ffmpeg_exe(),
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=red:s=160x90:d=0.5:r=12",
                    "-pix_fmt",
                    "yuv420p",
                    str(p),
                ],
                check=True,
                capture_output=True,
            )
            _TINY_MP4 = p.read_bytes()
    return _TINY_MP4


def wait_for(client, job_id, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"succeeded", "failed", "cancelled"}:
            return job
        time.sleep(0.2)
    raise AssertionError("job did not finish in time")


def test_health_and_text_to_video():
    with TestClient(app) as client:
        assert client.get("/api/health").json()["mode"] == "live"
        r = client.post(
            "/api/jobs",
            data={
                "mode": "text_to_video",
                "prompt": "a cat on the moon",
                "model_type": "ltx2_22B_distilled",
            },
        )
        assert r.status_code == 201, r.text
        job = wait_for(client, r.json()["id"])
        assert job["status"] == "succeeded", job
        assert job["output_names"], job
        f = client.get(f"/api/jobs/{job['id']}/files/{job['output_names'][0]}")
        assert f.status_code == 200 and len(f.content) > 0


def test_video_recreate_transforms_reference_in_live_mode():
    with TestClient(app) as client:
        original = _tiny_mp4()
        r = client.post(
            "/api/jobs",
            data={
                "mode": "video_recreate",
                "prompt": "same motion, neon night",
            },
            files=[("files", ("ref.mp4", original, "video/mp4"))],
        )
        assert r.status_code == 201, r.text
        job = wait_for(client, r.json()["id"])
        assert job["status"] == "succeeded", job
        assert job["output_names"][0].endswith(".mp4")
        out = client.get(f"/api/jobs/{job['id']}/files/{job['output_names'][0]}")
        # live mode really transforms: new mp4 bytes, not a copy of the upload
        assert (
            out.status_code == 200
            and out.content[4:8] == b"ftyp"
            and out.content != original
        )


def test_build_settings_uses_official_wangp_keys():
    """Keys must match WanGP docs/SETTINGS.md (checked on official site/repo)."""
    from pathlib import Path as _P
    from app.pipeline import build_settings

    # image_to_video: image_start + image_prompt_type "S" (official flag meaning)
    s = build_settings(
        {"mode": "image_to_video", "prompt": "x", "model_type": "i2v_2_2"},
        [_P("/tmp/a.png"), _P("/tmp/b.png")],
    )
    assert s["image_start"] == "/tmp/a.png"
    assert s["image_end"] == "/tmp/b.png"
    assert s["image_prompt_type"] == "SE"

    # video_recreate: control video goes in video_guide (NOT video_source,
    # which upstream reserves for continuation/post-processing edits).
    s = build_settings(
        {"mode": "video_recreate", "prompt": "x", "model_type": "vace_14B"},
        [_P("/tmp/ref.mp4"), _P("/tmp/ref2.mp4"), _P("/tmp/face.png")],
    )
    assert s["video_guide"] == "/tmp/ref.mp4"
    assert s["video_guide2"] == "/tmp/ref2.mp4"
    assert s["video_prompt_type"] == "V+"
    assert s["image_refs"] in (
        "/tmp/face.png",
        ["/tmp/face.png"],
    )  # official type: image or list
    assert "video_source" not in s

    # user advanced settings win over everything
    s = build_settings(
        {
            "mode": "video_recreate",
            "prompt": "x",
            "settings": {"video_prompt_type": "VG"},
        },
        [_P("/tmp/ref.mp4")],
    )
    assert s["video_prompt_type"] == "VG"


def test_models_endpoint_lists_verified_official_ids():
    with TestClient(app) as client:
        ids = {m["model_type"] for m in client.get("/api/models").json()["models"]}
    # Verified in upstream docs/MODELS.md recommended starting points (2026-12-28)
    assert {
        "bernini",
        "vace_14B",
        "minimax_h3_control_pruned",
        "t2v_2_2",
        "i2v_2_2",
        "ltx2_25_22B_distilled",
    } <= ids


def test_templates_endpoint_lists_named_templates():
    with TestClient(app) as client:
        names = {
            t["name"] for t in client.get("/api/oris/templates").json()["templates"]
        }
        assert {"Video Generator", "VACE Edit", "Image-to-Video"} <= names
        # former-name alias serves the same catalog
        assert client.get("/api/antwan/templates").json()["templates"]
        tpl = next(
            t
            for t in client.get("/api/oris/templates").json()["templates"]
            if t["name"] == "Video Generator"
        )
        assert (
            tpl["model_type"] == "ltx2_25_22B_distilled"
            and tpl["defaults"]["num_inference_steps"] == 8
        )


def test_download_all_zips_outputs():
    import io
    import zipfile

    with TestClient(app) as client:
        r = client.post("/api/jobs", data={"mode": "text_to_video", "prompt": "zip me"})
        job = wait_for(client, r.json()["id"])
        assert job["status"] == "succeeded", job
        z = client.get(f"/api/jobs/{job['id']}/download-all")
        assert z.status_code == 200 and "zip" in z.headers["content-type"]
        names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
        assert names == job["output_names"]
        assert client.get("/api/jobs/nope/download-all").status_code == 404


def test_wangp_checkout_endpoint():
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        info = client.get("/api/wangp").json()
        # The website works against a downloaded WanGP checkout at WANGP_ROOT;
        # /api/wangp reports exactly the same presence as /api/health.
        assert info["present"] is health["wangp_found"]
        assert info["wgp_py"].endswith("wgp.py")
        assert "counts" in info and "python" in info
        # validate endpoint applies the same mode/file requirements as jobs
        assert (
            client.post(
                "/api/wangp/validate", data={"mode": "video_recreate", "prompt": "x"}
            ).status_code
            == 422
        )
        assert (
            client.post("/api/wangp/validate", data={"mode": "nope"}).status_code == 422
        )


def test_validation():
    with TestClient(app) as client:
        # recreate without a video must be rejected
        r = client.post("/api/jobs", data={"mode": "video_recreate", "prompt": "x"})
        assert r.status_code == 422
        # bad extension
        r = client.post(
            "/api/jobs",
            data={"mode": "text_to_video", "prompt": "x"},
            files=[("files", ("evil.exe", b"x", "application/octet-stream"))],
        )
        assert r.status_code == 422
        assert client.get("/api/jobs/nope").status_code == 404
        # path traversal on file download
        assert client.get("/api/jobs/x/files/..%2F..%2Fsecret").status_code == 404


def test_gallery_download_all_zip():
    import io
    import zipfile

    with TestClient(app) as client:  # lifespan starts the queue worker
        r = client.post(
            "/api/jobs",
            data={
                "mode": "text_to_video",
                "prompt": "gallery zip check",
                "video_length": 24,
                "resolution": "640x360",
            },
        )
        assert r.status_code == 201
        job = r.json()
        done = wait_for(client, job["id"])
        assert done["status"] == "succeeded", done
        z = client.get("/api/gallery/download-all")
        assert z.status_code == 200 and z.headers["content-type"] == "application/zip"
        names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
        assert any(
            n.startswith(job["id"][:8] + "/") and n.endswith(".mp4") for n in names
        ), names


def test_list_jobs_limit_is_clamped():
    client = TestClient(app)
    one = client.get("/api/jobs?limit=1").json()["jobs"]
    assert len(one) <= 1
    neg = client.get("/api/jobs?limit=-5")
    assert neg.status_code == 200  # clamped to 1..500, never SQL LIMIT -1 (unbounded)
    assert len(neg.json()["jobs"]) <= 500


def test_serve_file_rejects_traversal_job_ids():
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={
                "mode": "text_to_video",
                "prompt": "traversal check",
                "video_length": 24,
                "resolution": "640x360",
            },
        )
        job = wait_for(client, r.json()["id"])
        assert job["status"] == "succeeded", job
        name = job["output_names"][0]
        ok = client.get(f"/api/jobs/{job['id']}/files/{name}")
        assert ok.status_code == 200  # legitimate file still serves
        for evil in ("..", "%2E%2E", "..%2F.."):
            resp = client.get(f"/api/jobs/{evil}/files/credentials.json")
            assert resp.status_code == 404, (evil, resp.status_code)
        trav = client.get(f"/api/jobs/{job['id']}/files/..%2F..%2Fcredentials.json")
        assert trav.status_code == 404


def test_health_reports_queue_state():
    with TestClient(app) as client:  # lifespan starts the worker
        h = client.get("/api/health").json()
        assert h["queue"]["worker_alive"] is True
        assert isinstance(h["queue"]["counts"], dict)
        assert all(isinstance(v, int) for v in h["queue"]["counts"].values())


def test_gallery_download_selected_zip():
    import io
    import zipfile

    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={
                "mode": "text_to_video",
                "prompt": "selected zip check",
                "video_length": 24,
                "resolution": "640x360",
            },
        )
        assert r.status_code == 201
        job = wait_for(client, r.json()["id"])
        assert job["status"] == "succeeded", job
        name = job["output_names"][0]
        z = client.post(
            "/api/gallery/download-selected",
            json={
                "items": [
                    {"job_id": job["id"], "name": name},
                    {"job_id": job["id"], "name": "../../etc/passwd"},
                ]
            },
        )
        assert z.status_code == 200 and z.headers["content-type"] == "application/zip"
        assert z.headers.get("x-selected-count") == "1"
        assert zipfile.ZipFile(io.BytesIO(z.content)).namelist() == [
            f"{job['id'][:8]}/{name}"
        ]
        assert (
            client.post(
                "/api/gallery/download-selected", json={"items": []}
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/gallery/download-selected",
                json={"items": [{"job_id": "../x", "name": name}]},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/gallery/download-selected",
                json={"items": [{"job_id": job["id"], "name": "../../etc/passwd"}]},
            ).status_code
            == 404
        )


class _StillConnected:
    async def is_disconnected(self):
        return False


def _first_sse_snapshot(instance=None):
    """Read the first SSE snapshot of /api/jobs/stream by calling the generator.

    TestClient cannot end an endless stream: leaving the `with client.stream`
    block waits for the app to finish, which never happens, and the test hangs
    (seen in CI on Python 3.10). Reading one chunk and closing the generator
    checks the same payload without that wait."""
    import asyncio
    import json

    import app.main as main_mod

    async def take_one():
        resp = await main_mod.stream_jobs(_StillConnected(), instance)
        assert resp.media_type == "text/event-stream"
        it = resp.body_iterator
        try:
            chunk = await it.__anext__()
        finally:
            await it.aclose()
        return chunk

    chunk = asyncio.run(asyncio.wait_for(take_one(), 20))
    text = chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
    assert text.startswith("data:"), text[:80]
    return json.loads(text[len("data:") :].strip())


def test_jobs_stream_pushes_public_rows():
    """SSE feed: immediate snapshot of the public job rows (basenames only)."""
    from app import db as _db

    _db.create_job(prompt="stream-snapshot-job")
    rows = _first_sse_snapshot()
    assert isinstance(rows, list)
    assert any(j["prompt"] == "stream-snapshot-job" for j in rows)


def test_jobs_stream_scoped_to_instance():
    from app import db as _db

    _db.create_job(prompt="scoped-stream-job", instance_id="studio-b")
    rows = _first_sse_snapshot("studio-a")
    assert not any(j["prompt"] == "scoped-stream-job" for j in rows)
    assert all(j.get("instance_id") == "studio-a" for j in rows)


def test_jobs_stream_ends_when_client_disconnects():
    """The SSE generator must stop once the browser is gone; otherwise every
    closed tab leaves a loop polling the DB forever (and can stall shutdown)."""
    import asyncio

    import app.main as main_mod

    class _Req:
        def __init__(self):
            self.checks = 0

        async def is_disconnected(self):
            self.checks += 1
            return self.checks > 2

    async def drain():
        resp = await main_mod.stream_jobs(_Req(), None)
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk)
        return chunks

    chunks = asyncio.run(asyncio.wait_for(drain(), 20))
    first = chunks[0].decode() if isinstance(chunks[0], bytes) else chunks[0]
    assert chunks and first.startswith("data:")
