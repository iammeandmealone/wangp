"""Search discovery: /robots.txt + live /sitemap.xml.

Public pages (/, /offering, /showcase, /pricing, shared /s/<id>) are
indexable; the studio shell and API are disallowed. The sitemap is
generated live, so shared videos appear without a rebuild — and
private/unfinished jobs never do.
"""

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.main import app


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _job(public, finished=True):
    user = db.create_user(f"crawl-{uuid.uuid4().hex[:8]}@example.com", "hash")
    job = db.create_job(prompt="crawl me", mode="text_to_video", user_id=user["id"])
    if finished:
        out_dir = db.job_output_dir(job["id"])
        out_dir.mkdir(parents=True, exist_ok=True)
        clip = out_dir / "clip.mp4"
        clip.write_bytes(b"fake-mp4-bytes")
        db.update_job(job["id"], outputs=[str(clip)], status="succeeded")
    if public:
        db.set_job_public(job["id"], True)
    return job


def test_robots_txt_rules(client):
    res = client.get("/robots.txt")
    assert res.status_code == 200
    assert "text/plain" in res.headers["content-type"]  # not the SPA shell
    body = res.text
    assert "User-agent: *" in body
    assert "Disallow: /api/" in body
    assert "Disallow: /jobs" in body
    assert "Sitemap: http://testserver/sitemap.xml" in body


def test_sitemap_lists_public_pages(client):
    res = client.get("/sitemap.xml")
    assert res.status_code == 200
    assert "application/xml" in res.headers["content-type"]
    body = res.text
    for path in ("/", "/offering", "/showcase", "/pricing"):
        assert f"<loc>http://testserver{path}</loc>" in body, path
    assert '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' in body


def test_sitemap_includes_only_shared_finished(client):
    shared = _job(public=True, finished=True)
    private = _job(public=False, finished=True)
    queued_shared = _job(public=True, finished=False)

    body = client.get("/sitemap.xml").text
    assert f"<loc>http://testserver/s/{shared['id']}</loc>" in body
    assert f"/s/{private['id']}" not in body
    assert f"/s/{queued_shared['id']}" not in body
