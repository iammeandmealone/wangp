"""Social-share meta: public pages ship OG/Twitter/JSON-LD in the HTML.

Link unfurlers don't run JS, so /s/<id>, /offering, /showcase and
/pricing must carry real preview tags server-side
(the models are not ours, so there are no per-model pages). Private jobs must
leak nothing (generic card only), and prompts are escaped.
"""

import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import pytest

DIST_INDEX = ROOT / "frontend" / "dist" / "index.html"


@pytest.fixture()
def client():
    if not DIST_INDEX.exists():
        pytest.skip("frontend/dist not built; run npm run build")
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c


def _finished_job(prompt, public=False, model_type="minimax_h3_fl2va_pruned"):
    import app.db as db

    user = db.create_user(f"meta-{uuid.uuid4().hex[:8]}@example.com", "hash")
    job = db.create_job(
        prompt=prompt,
        mode="text_to_video",
        user_id=user["id"],
        model_type=model_type,
    )
    out_dir = db.job_output_dir(job["id"])
    out_dir.mkdir(parents=True, exist_ok=True)
    clip = out_dir / "clip.mp4"
    clip.write_bytes(b"fake-mp4-bytes")
    db.update_job(job["id"], outputs=[str(clip)], status="succeeded")
    if public:
        db.set_job_public(job["id"], True)
    return job


def test_shared_job_link_unfurls_with_video(client):
    job = _finished_job("a neon cat skateboarding", public=True)
    res = client.get(f"/s/{job['id']}", follow_redirects=False)
    assert res.status_code == 200
    html = res.text
    assert '<meta property="og:type" content="video.other">' in html
    assert f"/api/public/jobs/{job['id']}/files/clip.mp4" in html
    assert '<meta name="twitter:card" content="player">' in html
    assert "a neon cat skateboarding" in html  # og:title carries the prompt
    assert "MiniMax H3 FL2VA Pruned" in html
    assert '"@type": "VideoObject"' in html  # JSON-LD for search


def test_unshared_job_link_is_generic_only(client):
    job = _finished_job("totally private prompt xyzzy", public=False)
    html = client.get(f"/s/{job['id']}").text
    assert "totally private prompt xyzzy" not in html
    assert "og:video" not in html
    assert "Antwan — AI video studio" in html  # generic card


def test_offering_and_listing_pages_have_meta(client):
    html = client.get("/offering").text
    assert "The Antwan offering" in html
    assert "GPU you control" in html
    assert 'property="og:title"' in html

    showcase = client.get("/showcase").text
    assert "Showcase — Made with Antwan" in showcase
    pricing = client.get("/pricing").text
    assert "Pricing — Antwan" in pricing

    # The old /models pages are gone: orphan paths get only the static
    # default shell meta, never a per-model card.
    orphan = client.get("/models/minimax_h3_fl2va_pruned").text
    assert "Antwan model" not in orphan


def test_prompt_is_escaped_in_meta(client):
    payload = '"><script>alert(1)</script>'
    job = _finished_job(payload, public=True)
    html = client.get(f"/s/{job['id']}").text
    assert payload not in html
    assert "&quot;" in html and "&lt;script&gt;" in html


def test_studio_routes_keep_default_shell(client):
    # Injection is only for public pages; studio routes serve the plain shell.
    html = client.get("/jobs").text
    assert "Recreate Videos with WanGP" in html  # untouched <title>
    assert "og:video" not in html


def test_index_html_has_default_og():
    src = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert 'property="og:title"' in src
    assert 'name="twitter:card"' in src
