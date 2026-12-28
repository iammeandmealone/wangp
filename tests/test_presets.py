import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app import presets  # noqa: E402
from app.main import app  # noqa: E402


def test_presets_endpoint_and_filter():
    assert len(presets.ANTWAN_PRESETS) >= 5
    with TestClient(app) as client:
        r = client.get("/api/presets")
        assert r.status_code == 200
        items = r.json()["presets"]
        assert len(items) == len(presets.ANTWAN_PRESETS)
        assert all("id" in p and "name" in p and "mode" in p for p in items)

        r_i2v = client.get("/api/presets?mode=image_to_video")
        assert r_i2v.status_code == 200
        assert all(p["mode"] == "image_to_video" for p in r_i2v.json()["presets"])
        assert len(r_i2v.json()["presets"]) >= 1
