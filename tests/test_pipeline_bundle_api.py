"""Pipeline-bundle single-button install API: download -> verify ->
extract -> status, driven end-to-end with a real bundle zip built by
tools/build_pipeline_bundle.py from a stub WanGP checkout (file:// URL,
no network). The background thread is polled via the status endpoint,
exactly like the Setup UI does.
"""
import os
import sys
import time
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "backend"))
sys.path.insert(0, str(REPO / "tools"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault("DATA_DIR", str(REPO / "data" / "test"))

from fastapi.testclient import TestClient  # noqa: E402
from app import config, main, pipeline_bundle  # noqa: E402
import build_pipeline_bundle as bpb  # noqa: E402
import install_pipeline_bundle as ipb  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "PIPELINE_BUNDLE_URL", "")
    pipeline_bundle.reset_state()
    yield TestClient(main.app), data_dir
    pipeline_bundle.reset_state()


def _fake_wangp(tmp_path: Path) -> Path:
    wan = tmp_path / "WanGP-src"
    wan.mkdir()
    (wan / "wgp.py").write_text("WAN = True\n")
    (wan / "requirements.txt").write_text("# stub wanGP requirements\n")
    return wan


def _build_bundle(tmp_path: Path, version="apitest") -> Path:
    out = tmp_path / "wangp-pipeline-bundle.zip"
    bpb.build_bundle(out, wangp_root=_fake_wangp(tmp_path), version=version)
    return out


def _wait_status(client: TestClient, want: str, timeout=30.0) -> dict:
    deadline = time.monotonic() + timeout
    status = client.get("/api/pipeline-bundle/status").json()
    while status.get("state") != want:
        assert time.monotonic() < deadline, f"status never became {want}: {status}"
        time.sleep(0.1)
        status = client.get("/api/pipeline-bundle/status").json()
    return status


def test_bundle_install_happy_path(client, tmp_path):
    api_client, data_dir = client
    bundle = _build_bundle(tmp_path)

    r = api_client.post("/api/pipeline-bundle/install",
                        json={"url": bundle.as_uri()})
    assert r.status_code == 200
    assert r.json()["state"] in ("running", "succeeded")

    status = _wait_status(api_client, "succeeded")
    result = status["result"]
    assert result["version"] == "apitest"
    assert result["files"] >= 7
    assert result["wangp_root"].endswith("pipeline-bundle/WanGP")
    assert result["install_command"].endswith("install_pipeline.py")
    extracted = data_dir / "pipeline-bundle"
    assert (extracted / "WanGP" / "wgp.py").read_text() == "WAN = True\n"
    # the bundled standalone installer agrees the extraction is intact
    assert ipb.verify_bundle(extracted, ipb.load_manifest(extracted)) == []


def test_bundle_install_tampered_zip_fails_before_extract(client, tmp_path):
    api_client, data_dir = client
    bundle = _build_bundle(tmp_path)
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(bundle) as zin, zipfile.ZipFile(tampered, "w") as zout:
        for name in zin.namelist():
            data = zin.read(name)
            if name == "WanGP/wgp.py":
                data = b"XXN = True\n"  # same size as stub: forces the sha256 path
            zout.writestr(name, data)

    api_client.post("/api/pipeline-bundle/install",
                    json={"url": tampered.as_uri()})
    status = _wait_status(api_client, "failed")
    assert "sha256 mismatch" in status["message"]
    assert "WanGP/wgp.py" in status["message"]
    # verification happens before extraction: nothing was installed
    assert not (data_dir / "pipeline-bundle" / "WanGP" / "wgp.py").exists()


def test_bundle_install_without_any_url_fails_cleanly(client):
    api_client, _data_dir = client
    r = api_client.post("/api/pipeline-bundle/install", json={})
    assert r.status_code == 200
    status = _wait_status(api_client, "failed")
    assert "No bundle URL" in status["message"]
    assert "PIPELINE_BUNDLE_URL" in status["message"]


def test_bundle_install_is_single_flight(client, tmp_path, monkeypatch):
    api_client, _data_dir = client
    bundle = _build_bundle(tmp_path)
    real_download = pipeline_bundle._download

    def slow_download(url, dest):
        time.sleep(2.0)
        return real_download(url, dest)
    monkeypatch.setattr(pipeline_bundle, "_download", slow_download)

    first = api_client.post("/api/pipeline-bundle/install",
                            json={"url": bundle.as_uri()}).json()
    assert first["state"] == "running"
    second = api_client.post("/api/pipeline-bundle/install",
                             json={"url": bundle.as_uri()}).json()
    assert second["state"] == "running"
    assert second["started_at"] == first["started_at"]  # no restart happened
    _wait_status(api_client, "succeeded")


def test_bundle_endpoints_require_key_when_configured(client, monkeypatch):
    api_client, _data_dir = client
    monkeypatch.setattr(config, "API_KEY", "test-secret")
    assert api_client.get("/api/pipeline-bundle/status").status_code == 401
    assert api_client.post("/api/pipeline-bundle/install", json={}).status_code == 401
    ok = api_client.get("/api/pipeline-bundle/status",
                        headers={"X-API-Key": "test-secret"})
    assert ok.status_code == 200
    assert ok.json()["state"] == "idle"


def test_setup_panel_and_api_client_wired():
    """Frontend contract: one Install button, URL override, status polling,
    and the consolidated install command shown copyable on success."""
    setup = (REPO / "frontend" / "src" / "components" / "SetupView.tsx").read_text(encoding="utf-8")
    api = (REPO / "frontend" / "src" / "api.ts").read_text(encoding="utf-8")
    types = (REPO / "frontend" / "src" / "types.ts").read_text(encoding="utf-8")
    assert "Install pipeline bundle" in setup
    assert "Pipeline bundle URL" in setup
    assert "pipelineBundleStatus" in setup and "setInterval" in setup
    assert "Consolidated install command" in setup
    assert "Copy install command" in setup
    assert "PIPELINE_BUNDLE_URL" in setup
    assert "pipelineBundleInstall" in api and "/api/pipeline-bundle/install" in api
    assert "pipelineBundleStatus" in api and "/api/pipeline-bundle/status" in api
    assert "interface PipelineBundleStatus" in types
    assert "install_command" in types
