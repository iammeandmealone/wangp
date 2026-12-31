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


def test_list_presets_returns_copies_not_shared_dicts():
    """Mutating a returned preset must not corrupt the shared catalog."""
    first = presets.list_presets()
    first[0]["name"] = "MUTATED"
    first[0]["video_length"] = 99999
    again = presets.list_presets()
    assert again[0]["name"] == presets.ANTWAN_PRESETS[0]["name"]
    assert again[0]["video_length"] == presets.ANTWAN_PRESETS[0]["video_length"]


def test_list_presets_tolerates_non_string_mode():
    assert presets.list_presets(["image_to_video"]) == []  # garbage in, empty out
    assert len(presets.list_presets("image_to_video")) >= 1
