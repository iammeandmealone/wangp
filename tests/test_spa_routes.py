"""Client routes (/jobs, /flow, ...) must load the app; API misses must stay JSON 404s."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DIST_INDEX = ROOT / "frontend" / "dist" / "index.html"


@pytest.fixture()
def client():
    if not DIST_INDEX.exists():
        pytest.skip("frontend/dist not built; run npm run build")
    from fastapi.testclient import TestClient
    from backend.app.main import app
    return TestClient(app)


@pytest.mark.parametrize("path", ["/jobs", "/flow", "/gallery", "/create", "/setup", "/oris"])
def test_client_routes_serve_the_app(client, path):
    res = client.get(path)
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]
    assert '<div id="root">' in res.text or 'id="root"' in res.text


def test_unknown_api_path_is_still_json_404(client):
    res = client.get("/api/does-not-exist")
    assert res.status_code == 404
    assert "application/json" in res.headers["content-type"]


def test_missing_asset_is_404_not_html(client):
    res = client.get("/assets/does-not-exist.js")
    assert res.status_code == 404
