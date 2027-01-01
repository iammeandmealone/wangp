"""End-to-end API tests with the real live pipeline (ffmpeg, no GPU needed).

Run: pip install -r backend/requirements-dev.txt
     python -m pytest tests/ -q
"""

import os
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

import pytest  # noqa: E402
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


def _sse_events(instance=None, max_events=1):
    """Drive the SSE endpoint directly and stop after ``max_events`` chunks.

    Deliberately NOT through TestClient: an infinite stream kept open by
    ``client.stream(...)`` makes the client's portal shutdown wait on the event
    loop, and on 3.10 (anyio + asyncio) that wait never returns — the 3.10 CI
    leg hung exactly here, in testclient.__exit__ -> start_blocking_portal ->
    join. Pulling from the response's own iterator and closing it exercises the
    same generator without owning a server loop.
    """
    import asyncio

    from starlette.requests import Request

    from app.main import stream_jobs

    async def receive():
        await asyncio.sleep(3600)  # a client that never disconnects

    async def collect():
        request = Request({"type": "http", "method": "GET", "headers": []}, receive)
        resp = await stream_jobs(request, instance)
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk)
            if len(chunks) >= max_events:
                break
        await resp.body_iterator.aclose()
        return resp, chunks

    return asyncio.run(collect())


def test_jobs_stream_pushes_public_rows():
    """SSE feed: immediate snapshot of the public job rows (basenames only)."""
    import json as _json

    from app import db as _db

    _db.create_job(prompt="stream-snapshot-job")
    resp, chunks = _sse_events()
    assert resp.media_type == "text/event-stream"
    line = chunks[0].splitlines()[0]
    assert line.startswith("data:")
    rows = _json.loads(line[len("data:") :].strip())
    assert isinstance(rows, list)
    assert any(j["prompt"] == "stream-snapshot-job" for j in rows)


def test_jobs_stream_scoped_to_instance():
    import json as _json

    from app import db as _db

    _db.create_job(prompt="scoped-stream-job", instance_id="studio-b")
    _db.create_job(prompt="studio-a-job", instance_id="studio-a")
    _, chunks = _sse_events(instance="studio-a")
    rows = _json.loads(chunks[0].splitlines()[0][len("data:") :].strip())
    assert not any(j["prompt"] == "scoped-stream-job" for j in rows)
    assert any(j["prompt"] == "studio-a-job" for j in rows)
    assert all(j.get("instance_id") == "studio-a" for j in rows)


def test_stream_stops_polling_once_the_client_disconnects():
    """An orphaned feed would poll sqlite for a browser that is gone.

    Cancelling the generator is the server's job and not every server does it,
    so the generator checks for a disconnect itself and returns.
    """
    import asyncio

    from starlette.requests import Request

    from app import db as _db
    from app.main import stream_jobs

    calls = {"n": 0}
    real = _db.list_jobs

    def counting(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    seen = {"n": 0}

    async def receive():
        # connected for the first look, gone on the next one: the generator has
        # to notice by itself, not lean on the server cancelling it
        seen["n"] += 1
        if seen["n"] == 1:
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def first_chunk():
        request = Request({"type": "http", "method": "GET", "headers": []}, receive)
        resp = await stream_jobs(request, "default")
        chunks = []
        async for chunk in resp.body_iterator:  # the generator must end by itself
            chunks.append(chunk)
        return chunks

    _db.list_jobs = counting
    try:
        chunks = asyncio.run(first_chunk())
        assert chunks, "the first snapshot must still be delivered"
        assert calls["n"] == 1, f"kept polling after the disconnect: {calls['n']} reads"
    finally:
        _db.list_jobs = real


def test_public_job_lists_only_outputs_that_still_exist(tmp_path):
    import sys
    from pathlib import Path as P

    sys.path.insert(0, str(P(__file__).resolve().parents[1] / "backend"))
    from app import main as m

    real = tmp_path / "kept.mp4"
    real.write_bytes(b"x")
    gone = tmp_path / "deleted.mp4"
    out = m._public_job(
        {"id": "j", "status": "succeeded", "outputs": [str(real), str(gone)]}
    )
    assert out["output_names"] == ["kept.mp4"]


def test_form_uploads_named_like_the_web_form_reach_the_job():
    """The Create form posts start_image / ref_video, not `files`. Both must count as inputs,
    otherwise image-to-video and recreate jobs fail with 'needs an upload'."""
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16  # only the extension is checked here
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={"mode": "image_to_video", "prompt": "the still comes alive"},
            files={"start_image": ("still.png", png, "image/png")},
        )
        assert r.status_code == 201, r.text
        assert r.json()["input_names"] == ["still.png"], r.json()

        # with no image at all, the rule still rejects the job before it is queued
        r = client.post(
            "/api/jobs", data={"mode": "image_to_video", "prompt": "no image"}
        )
        assert r.status_code == 422, r.text

        # the generic `files` list keeps working
        r = client.post(
            "/api/jobs",
            data={"mode": "image_to_video", "prompt": "generic"},
            files={"files": ("gen.png", png, "image/png")},
        )
        assert r.status_code == 201, r.text
        assert r.json()["input_names"] == ["gen.png"], r.json()


def test_recreate_reference_video_from_the_form_reaches_the_job():
    fake_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={"mode": "video_recreate", "prompt": "same motion, new subject"},
            files={"ref_video": ("ref.mp4", fake_mp4, "video/mp4")},
        )
        assert r.status_code == 201, r.text
        assert r.json()["input_names"] == ["ref.mp4"], r.json()


def test_delete_job_returns_204_with_no_body():
    """A 204 must have an empty body; a 'null' body made the server log a Content-Length error."""
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs", data={"mode": "text_to_video", "prompt": "delete me please"}
        )
        assert r.status_code == 201, r.text
        d = client.delete(f"/api/jobs/{r.json()['id']}")
        assert d.status_code == 204
        assert d.content == b""


# --------------------------------------------------------------------------- #
# Hardening: rejected submissions leave no orphan queued jobs; uploads are
# count/total capped with partial-save cleanup; zip downloads stream from
# temp files; oversize form/message fields are rejected cleanly.
# --------------------------------------------------------------------------- #
def _jobs_with_prompt(client, marker):
    rows = client.get("/api/jobs?limit=500").json()["jobs"]
    return [j for j in rows if marker in (j.get("prompt") or "")]


def test_create_job_bad_file_type_leaves_no_orphan():
    marker = "orphan-marker-badext-7f3a"
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={"mode": "image_to_video", "prompt": marker},
            files={"files": ("evil.exe", b"x", "application/octet-stream")},
        )
        assert r.status_code == 422, r.text
        assert _jobs_with_prompt(client, marker) == []


def test_create_job_too_many_files_leaves_no_orphan():
    marker = "orphan-marker-manyfiles-7f3a"
    files = [("files", (f"f{i}.png", b"x", "image/png")) for i in range(11)]
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs", data={"mode": "image_to_video", "prompt": marker}, files=files
        )
        assert r.status_code == 422 and "too many files" in r.text, r.text
        assert _jobs_with_prompt(client, marker) == []


def test_create_job_missing_mode_file_leaves_no_orphan():
    marker = "orphan-marker-nofile-7f3a"
    with TestClient(app) as client:
        r = client.post("/api/jobs", data={"mode": "image_to_video", "prompt": marker})
        assert r.status_code == 422, r.text
        assert _jobs_with_prompt(client, marker) == []


def test_create_job_rejects_oversize_prompt_and_settings():
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs", data={"mode": "text_to_video", "prompt": "x" * 8001}
        )
        assert r.status_code == 422, r.text
        r = client.post(
            "/api/jobs",
            data={"mode": "text_to_video", "prompt": "ok", "settings": "x" * 1_000_001},
        )
        assert r.status_code == 413, r.text


def test_retry_job_with_vanished_inputs_is_422():
    from app import db as _db

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={"mode": "image_to_video", "prompt": "retry-vanish-marker"},
            files={"start_image": ("still.png", png, "image/png")},
        )
        assert r.status_code == 201, r.text
        job_id = r.json()["id"]
        row = _db.get_job(job_id)
        assert row and row["inputs"]
        Path(row["inputs"][0]).unlink()
        rr = client.post(f"/api/jobs/{job_id}/retry")
        assert rr.status_code == 422, rr.text
        assert "no longer exist" in rr.text
        assert len(_jobs_with_prompt(client, "retry-vanish-marker")) == 1  # no new job


def test_download_all_rejects_traversal_job_id():
    with TestClient(app) as client:
        r = client.get("/api/jobs/%2E%2E/download-all")
        assert r.status_code == 404, r.text


def test_gallery_download_all_streams_and_cleans_temp_zip():
    from app import config as _config
    from app import db as _db

    with TestClient(app) as client:
        r = client.post(
            "/api/jobs", data={"mode": "text_to_video", "prompt": "zip-cleanup-marker"}
        )
        assert r.status_code == 201, r.text
        job_id = r.json()["id"]
        out_dir = _db.job_output_dir(job_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "clip.mp4").write_bytes(b"fake-video-bytes")
        _db.update_job(job_id, outputs=[str(out_dir / "clip.mp4")])
        d = client.get("/api/gallery/download-all")
        assert d.status_code == 200 and d.content[:2] == b"PK", d.text
    zip_tmp = _config.OUTPUT_DIR / "zip_tmp"
    leftovers = list(zip_tmp.glob("*.zip")) if zip_tmp.exists() else []
    assert leftovers == []


def test_agent_message_bounds():
    with TestClient(app) as client:
        s = client.post("/api/oris/sessions", json={})
        assert s.status_code == 201, s.text
        sid = s.json()["id"]
        r = client.post(
            f"/api/oris/sessions/{sid}/messages", data={"message": "x" * 20_001}
        )
        assert r.status_code == 422 and "too long" in r.text, r.text
        r = client.post(
            f"/api/oris/sessions/{sid}/messages",
            data={"message": "hi", "context": "x" * 100_001},
        )
        assert r.status_code == 413 and "context is too large" in r.text, r.text


def test_series_upload_failure_cleans_partials():
    from app import oris as _oris

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    with TestClient(app) as client:
        s = client.post("/api/oris/sessions", json={})
        assert s.status_code == 201, s.text
        sid = s.json()["id"]
        upload_dir = _oris.oris_upload_dir(sid)
        before = set(upload_dir.iterdir()) if upload_dir.exists() else set()
        r = client.post(
            f"/api/oris/sessions/{sid}/series",
            data={"topic": "cleanup check", "mode": "text_to_video"},
            files=[
                ("files", ("ok.png", png, "image/png")),
                ("files", ("bad.exe", b"x", "application/octet-stream")),
            ],
        )
        assert r.status_code == 422, r.text
        after = set(upload_dir.iterdir()) if upload_dir.exists() else set()
        assert after == before


def test_frontend_validate_url_matches_backend_route():
    """The Create view's Validate button posts via api.validateWangp; its URL
    must name a real route (it pointed at /api/wangp/dry-run, which 404s —
    the backend route is /api/wangp/validate)."""
    api_ts = (
        Path(__file__).resolve().parents[1] / "frontend" / "src" / "api.ts"
    ).read_text(encoding="utf-8")
    assert '"/api/wangp/validate"' in api_ts
    assert '"/api/wangp/dry-run"' not in api_ts
    with TestClient(app) as client:
        r = client.post(
            "/api/wangp/validate",
            data={"mode": "text_to_video", "prompt": "route check"},
        )
        assert r.status_code != 404, r.text


def test_app_serves_even_when_worker_start_fails(monkeypatch):
    # A pool that cannot start at boot must degrade visibly (/api/health
    # still answers and reports liveness), not take the whole app down.
    import app.main as main_mod

    def _boom():
        raise RuntimeError("pool unavailable")

    monkeypatch.setattr(main_mod, "start_worker", _boom)
    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert "scheduler_alive" in body


def test_oris_message_runs_off_the_event_loop(monkeypatch):
    # Regression: the non-streaming Oris send ran handle_message() directly
    # in the async handler, freezing /api/health, job polling and SSE for
    # the whole chat. It must run in a worker thread (like the stream twin).
    import threading

    import app.oris as oris_mod

    idents: dict = {}

    real_get_session = oris_mod.get_session

    def probe_get_session(*a, **k):
        # The handler's first synchronous call runs on the event loop thread.
        idents.setdefault("handler", threading.get_ident())
        return real_get_session(*a, **k)

    def fake_handle(session_id, message, attachments, ctx, *a, **k):
        idents["handle"] = threading.get_ident()
        return {
            "planner": "local",
            "steps": [],
            "user_message": {},
            "assistant_message": {},
        }

    with TestClient(app) as client:
        sid = client.post("/api/oris/sessions", json={"title": "t"}).json()["id"]
        monkeypatch.setattr(oris_mod, "get_session", probe_get_session)
        monkeypatch.setattr(oris_mod, "handle_message", fake_handle)
        r = client.post(f"/api/oris/sessions/{sid}/messages", data={"message": "hi"})
        assert r.status_code == 200
    assert idents["handle"] != idents["handler"]


def test_series_generation_runs_off_the_event_loop(monkeypatch):
    # Same class of bug: series planning ran synchronously in the handler.
    import threading

    import app.oris as oris_mod

    idents: dict = {}

    real_get_session = oris_mod.get_session

    def probe_get_session(*a, **k):
        idents.setdefault("handler", threading.get_ident())
        return real_get_session(*a, **k)

    def fake_series(session_id, spec, attachments, *a, **k):
        idents["series"] = threading.get_ident()
        return {"status": "needs_input", "summary": "more detail please"}

    with TestClient(app) as client:
        sid = client.post("/api/oris/sessions", json={"title": "t"}).json()["id"]
        monkeypatch.setattr(oris_mod, "get_session", probe_get_session)
        monkeypatch.setattr(oris_mod, "generate_series_jobs", fake_series)
        r = client.post(f"/api/oris/sessions/{sid}/series", data={"topic": "a cat"})
        assert r.status_code == 422
    assert idents["series"] != idents["handler"]


def test_created_job_belongs_to_the_calling_instance():
    """A job created while a studio instance is selected must stay in it.

    It used to be stamped "default" regardless of X-Instance-Id, so a job
    created on any other instance was invisible in the list that had just
    accepted it.
    """
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={"mode": "text_to_video", "prompt": "instance job"},
            headers={"X-Instance-Id": "studio-work"},
        )
        assert r.status_code == 201, r.text
        job = r.json()
        assert job["instance_id"] == "studio-work"
        wait_for(client, job["id"])

        listed = client.get(
            "/api/jobs", headers={"X-Instance-Id": "studio-work"}
        ).json()
        assert any(j["id"] == job["id"] for j in listed["jobs"])
        other = client.get("/api/jobs", headers={"X-Instance-Id": "studio-home"}).json()
        assert not any(j["id"] == job["id"] for j in other["jobs"])
        # No header = the "default" workspace, never everybody's jobs.
        default = client.get("/api/jobs").json()
        assert not any(j["id"] == job["id"] for j in default["jobs"])
        assert all(j.get("instance_id") == "default" for j in default["jobs"])


def test_retry_stays_in_the_original_jobs_instance():
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={"mode": "text_to_video", "prompt": "retry me"},
            headers={"X-Instance-Id": "studio-work"},
        )
        job = r.json()
        wait_for(client, job["id"])
        retried = client.post(f"/api/jobs/{job['id']}/retry")
        assert retried.status_code == 201, retried.text
        assert retried.json()["instance_id"] == "studio-work"
        wait_for(client, retried.json()["id"])


def test_gallery_zip_is_scoped_to_the_named_instance(monkeypatch, tmp_path):
    """The `<a download>` link can only pass ?instance=, not a header."""
    import io
    import zipfile

    from app import db as _db

    out = tmp_path / "clip.mp4"
    out.write_bytes(b"not-really-a-video")
    ids = {}
    for scope in ("gallery-a", "gallery-b"):
        job = _db.create_job(prompt=f"gallery {scope}", instance_id=scope)
        _db.update_job(job["id"], outputs=[str(out)])
        ids[scope] = job["id"][:8]
    mine_a, mine_b = f"{ids['gallery-a']}/clip.mp4", f"{ids['gallery-b']}/clip.mp4"

    def arcnames(response):
        return zipfile.ZipFile(io.BytesIO(response.content)).namelist()

    with TestClient(app) as client:
        a = client.get("/api/gallery/download-all?instance=gallery-a")
        assert a.status_code == 200
        assert mine_a in arcnames(a) and mine_b not in arcnames(a)
        b = client.get(
            "/api/gallery/download-all", headers={"X-Instance-Id": "gallery-b"}
        )
        assert mine_b in arcnames(b) and mine_a not in arcnames(b)
        # No instance named: the whole studio (the bare link's old behaviour).
        everything = arcnames(client.get("/api/gallery/download-all"))
        assert mine_a in everything and mine_b in everything


def test_gallery_zip_refuses_a_selection_over_the_cap(monkeypatch, tmp_path):
    from app import db as _db
    from app import main as _main

    monkeypatch.setattr(_main, "MAX_ZIP_ENTRIES", 1)
    out = tmp_path / "clip.mp4"
    out.write_bytes(b"x")
    for _ in range(2):
        job = _db.create_job(prompt="cap me")
        _db.update_job(job["id"], outputs=[str(out)])

    with TestClient(app) as client:
        r = client.get("/api/gallery/download-all")
        assert r.status_code == 413
        assert "at most" in r.json()["detail"]
        leftovers = (_main.config.OUTPUT_DIR / "zip_tmp").glob("*.zip")
        assert not list(leftovers)  # a refused zip leaves no temp file


def test_gallery_zip_refuses_a_selection_over_the_byte_cap(monkeypatch, tmp_path):
    from app import db as _db
    from app import main as _main

    monkeypatch.setattr(_main, "MAX_ZIP_BYTES", 4)
    out = tmp_path / "clip.mp4"
    out.write_bytes(b"far more than four bytes")
    job = _db.create_job(prompt="bytes cap")
    _db.update_job(job["id"], outputs=[str(out)])

    with TestClient(app) as client:
        r = client.get("/api/gallery/download-all")
        assert r.status_code == 413
        assert "zip limit" in r.json()["detail"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("resolution", "832×480"),  # a Unicode multiplication sign, not an x
        ("resolution", "big"),
        ("resolution", "8x8"),  # below the floor
        ("resolution", "9000x480"),  # above the ceiling
        ("video_length", "0"),
        ("video_length", "100000"),
        ("num_inference_steps", "0"),
        ("num_inference_steps", "10000"),
        ("seed", "-5"),
        ("seed", str(2**32)),
    ],
)
def test_job_form_rejects_impossible_numbers(field, value):
    """A typo must be a 422 now, not a failed GPU job minutes later."""
    with TestClient(app) as client:
        data = {"mode": "text_to_video", "prompt": "numbers", field: value}
        r = client.post("/api/jobs", data=data)
        assert r.status_code == 422, r.text
        assert field in r.json()["detail"]
        # The dry-run validate endpoint shares the same checks.
        assert client.post("/api/wangp/validate", data=data).status_code == 422


def test_job_form_normalises_a_valid_resolution():
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={
                "mode": "text_to_video",
                "prompt": "normalise",
                "resolution": " 640X360 ",
            },
        )
        assert r.status_code == 201, r.text
        job = r.json()
        assert job["resolution"] == "640x360"
        wait_for(client, job["id"])


def test_health_queue_counts_describe_the_callers_instance():
    """A header-less probe sees `default` jobs at /api/jobs, so the counts in
    /api/health must describe `default` too — not every workspace on the box.
    """
    from app import db

    with TestClient(app) as client:
        mine = client.post(
            "/api/jobs",
            data={"mode": "text_to_video", "prompt": "mine"},
            headers={"X-Instance-Id": "counts-mine"},
        )
        assert mine.status_code == 201, mine.text
        assert wait_for(client, mine.json()["id"])["status"] == "succeeded"

        scoped = client.get("/api/health", headers={"X-Instance-Id": "counts-mine"})
        assert scoped.status_code == 200, scoped.text
        assert scoped.json()["instance_id"] == "counts-mine"
        assert scoped.json()["queue"]["counts"] == {"succeeded": 1}

        bare = client.get("/api/health")
        assert bare.json()["instance_id"] == "default"
        # `default` only: earlier tests in this file queue jobs there, and the
        # counts-mine workspace above must not be folded in.
        assert bare.json()["queue"]["counts"] == db.status_counts("default")


def test_upload_content_must_match_its_extension():
    """A "video" that is really HTML is refused at the door.

    The route checked the extension only, so this was stored as an input,
    handed to ffmpeg and to the renderer, and surfaced as a broken job. It is
    now a 422 with no job queued and no file left in the uploads dir.
    """
    from app import config as _config

    marker = "content-sniff-" + uuid.uuid4().hex[:8]
    html = b"<html><body><h1>not a video</h1></body></html>"
    uploads = Path(_config.UPLOAD_DIR)
    before = set(uploads.iterdir()) if uploads.exists() else set()
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={"mode": "video_recreate", "prompt": marker},
            files={"ref_video": ("clip.mp4", html, "video/mp4")},
        )
        assert r.status_code == 422, r.text
        assert "not a video" in r.json()["detail"]
        assert _jobs_with_prompt(client, marker) == []
    after = set(uploads.iterdir()) if uploads.exists() else set()
    assert after <= before, f"rejected upload left files behind: {after - before}"


def test_a_playlist_named_mp4_is_refused_before_ffmpeg_sees_it():
    """The content check is the friendly half of the ffmpeg hardening: this
    upload never reaches a demuxer at all."""
    marker = "playlist-sniff-" + uuid.uuid4().hex[:8]
    playlist = b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nhttp://127.0.0.1:9/x.ts\n"
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={"mode": "video_recreate", "prompt": marker},
            files={"ref_video": ("clip.mp4", playlist, "video/mp4")},
        )
        assert r.status_code == 422, r.text
        assert _jobs_with_prompt(client, marker) == []


def test_oris_attachments_are_content_checked_too():
    """The chat upload path shares _stream_save_uploads, so it shares the check."""
    sid = "sniff-" + uuid.uuid4().hex[:8]
    with TestClient(app) as client:
        client.post("/api/oris/sessions", json={"id": sid})
        r = client.post(
            f"/api/oris/sessions/{sid}/messages",
            data={"text": "look at this"},
            files={"files": ("ref.mp4", b"<html>nope</html>", "video/mp4")},
        )
        # the request is refused (4xx) rather than stored and planned around
        assert 400 <= r.status_code < 500, r.text
