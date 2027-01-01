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
    # These tests ship bundles over file:// (no network in CI). Local URLs are
    # opt-in in production — see test_bundle_refuses_local_urls_by_default.
    monkeypatch.setattr(config, "PIPELINE_BUNDLE_ALLOW_LOCAL", True)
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


# --- the URL/path policy and install atomicity ------------------------------ #


def _client_without_local(monkeypatch, tmp_path):
    """A studio that has not opted into file:// or private hosts."""
    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "PIPELINE_BUNDLE_URL", "")
    monkeypatch.setattr(config, "PIPELINE_BUNDLE_ALLOW_LOCAL", False)
    pipeline_bundle.reset_state()
    return TestClient(main.app), data_dir


def _rewrite_manifest(bundle: Path, mutate) -> Path:
    """Copy ``bundle`` with its manifest.json passed through ``mutate``."""
    out = bundle.with_name(bundle.stem + "-edited.zip")
    with zipfile.ZipFile(bundle) as zin, zipfile.ZipFile(out, "w") as zout:
        for name in zin.namelist():
            data = zin.read(name)
            if name == "manifest.json":
                import json

                data = json.dumps(mutate(json.loads(data))).encode()
            zout.writestr(name, data)
    return out


def test_bundle_refuses_a_local_url_by_default(monkeypatch, tmp_path):
    api_client, data_dir = _client_without_local(monkeypatch, tmp_path)
    bundle = _build_bundle(tmp_path)
    api_client.post("/api/pipeline-bundle/install", json={"url": bundle.as_uri()})
    status = _wait_status(api_client, "failed")
    assert "PIPELINE_BUNDLE_ALLOW_LOCAL" in status["message"]
    assert not (data_dir / "pipeline-bundle").exists()


def test_bundle_refuses_internal_hosts_by_default(monkeypatch, tmp_path):
    """No SSRF: the cloud metadata endpoint is a caller-supplied URL away."""
    api_client, data_dir = _client_without_local(monkeypatch, tmp_path)
    for url in (
        "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
        "http://127.0.0.1:8000/api/credentials",
        "http://localhost:11434/api/tags",
    ):
        api_client.post("/api/pipeline-bundle/install", json={"url": url})
        status = _wait_status(api_client, "failed")
        assert "local/private address" in status["message"], status["message"]
        assert "PIPELINE_BUNDLE_ALLOW_LOCAL" in status["message"]
        pipeline_bundle.reset_state()
    assert not (data_dir / "pipeline-bundle").exists()


def test_bundle_refuses_an_unsupported_scheme(monkeypatch, tmp_path):
    api_client, _data_dir = _client_without_local(monkeypatch, tmp_path)
    api_client.post(
        "/api/pipeline-bundle/install", json={"url": "ftp://example.com/bundle.zip"}
    )
    status = _wait_status(api_client, "failed")
    assert "unsupported bundle URL scheme" in status["message"]


def test_manifest_paths_cannot_escape_the_bundle(client, tmp_path):
    """The manifest is remote input: ../../ must not write outside the bundle."""
    api_client, data_dir = client
    bundle = _build_bundle(tmp_path)

    def escape(manifest):
        manifest["external"] = [
            {
                "name": "Evil",
                "url": (tmp_path / "payload.zip").as_uri(),
                "dest": "../../escaped.zip",
                "extract_to": "../../escaped",
            }
        ]
        return manifest

    edited = _rewrite_manifest(bundle, escape)
    api_client.post("/api/pipeline-bundle/install", json={"url": edited.as_uri()})
    status = _wait_status(api_client, "failed")
    assert "refusing a bundle path outside" in status["message"], status["message"]
    assert not (data_dir.parent / "escaped.zip").exists()
    assert not (data_dir.parent / "escaped").exists()
    assert not (data_dir / "pipeline-bundle").exists()  # nothing installed


def test_a_failed_external_keeps_the_previous_install(client, tmp_path):
    """The old tree is only replaced once the new one is complete."""
    api_client, data_dir = client
    good = _build_bundle(tmp_path, version="v1")
    api_client.post("/api/pipeline-bundle/install", json={"url": good.as_uri()})
    assert _wait_status(api_client, "succeeded")["result"]["version"] == "v1"
    installed = data_dir / "pipeline-bundle" / "WanGP" / "wgp.py"
    assert installed.read_text() == "WAN = True\n"

    # A v2 that does not embed WanGP, so its manifest external actually runs —
    # and that external has nothing behind it (a file:// URL to a missing zip).
    broken = tmp_path / "v2-bundle.zip"
    bpb.build_bundle(broken, version="v2")  # no wangp_root: WanGP is external

    def bad_external(manifest):
        manifest["external"] = [
            {
                "name": "WanGP",
                "url": (tmp_path / "does-not-exist.zip").as_uri(),
                "dest": "WanGP.zip",
                "extract_to": "WanGP",
                "sha256": None,
            }
        ]
        return manifest

    api_client.post(
        "/api/pipeline-bundle/install",
        json={"url": _rewrite_manifest(broken, bad_external).as_uri()},
    )
    status = _wait_status(api_client, "failed")
    assert status["state"] == "failed"
    # v1 is still installed and intact, and no staging tree is left behind.
    assert installed.read_text() == "WAN = True\n"
    assert not (data_dir / "pipeline-bundle.new").exists()


def test_startup_sweeps_a_killed_install(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    staging = data_dir / "pipeline-bundle.new"
    staging.mkdir(parents=True)
    (staging / "half-written").write_text("x")
    (data_dir / "pipeline-bundle.zip.part").write_text("partial")
    assert pipeline_bundle.sweep_leftovers() == 2
    assert not staging.exists()
    assert not (data_dir / "pipeline-bundle.zip.part").exists()
