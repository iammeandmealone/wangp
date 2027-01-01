"""Pipeline bundle (single download) tests — tools/build_pipeline_bundle.py
+ tools/install_pipeline_bundle.py. Everything runs offline on tiny fake
inputs: a stub WanGP checkout (wgp.py + requirements), a fake weight file,
and a file:// artifact for the installer's external-download path.
"""
import hashlib
import json
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

import pytest  # noqa: E402
import build_pipeline_bundle as bpb  # noqa: E402
import install_pipeline_bundle as ipb  # noqa: E402


def _fake_wangp(tmp_path: Path) -> Path:
    wan = tmp_path / "WanGP-src"
    (wan / "pkg").mkdir(parents=True)
    (wan / ".git").mkdir()
    (wan / "__pycache__").mkdir()
    (wan / "wgp.py").write_text("WAN = True\n")
    (wan / "requirements.txt").write_text("# stub wanGP requirements\n")
    (wan / "pkg" / "mod.py").write_text("x = 1\n")
    (wan / ".git" / "config").write_text("junk\n")
    (wan / "__pycache__" / "x.pyc").write_text("junk\n")
    return wan


def _zip_names(bundle: Path) -> list[str]:
    with zipfile.ZipFile(bundle) as zf:
        return zf.namelist()


def _manifest(bundle: Path) -> dict:
    with zipfile.ZipFile(bundle) as zf:
        return json.loads(zf.read("manifest.json"))


def test_build_bundle_embeds_wangp_and_weights(tmp_path):
    wan = _fake_wangp(tmp_path)
    weights = tmp_path / "tela-weights"
    weights.mkdir()
    (weights / "fl2va.safetensors").write_bytes(b"\x00\x01fake-weights")
    out = tmp_path / "wangp-pipeline-bundle.zip"

    summary = bpb.build_bundle(out, wangp_root=wan, weights_dirs=[weights],
                               version="test1")
    names = _zip_names(out)
    for expected in ("manifest.json", "install_pipeline.py", "README-BUNDLE.md",
                     "requirements-bridge.txt", "colab/colab_runner.py",
                     "colab/wangp_colab_bridge.py", "colab/WanGP_Colab.ipynb",
                     "WanGP/wgp.py", "WanGP/pkg/mod.py",
                     "weights/tela-weights/fl2va.safetensors"):
        assert expected in names, expected
    # VCS/cache junk from the source checkout never ships
    assert not any(".git/" in n or "__pycache__" in n for n in names)

    manifest = _manifest(out)
    assert manifest["version"] == "test1"
    assert manifest["wangp"]["embedded"] is True
    assert manifest["external"] == []
    assert manifest["pip_requirements"] == ["requirements-bridge.txt",
                                            "WanGP/requirements.txt"]
    assert summary["weights"] == 1
    # manifest hashes match the actual zip member bytes
    meta = {f["path"]: f for f in manifest["files"]}
    with zipfile.ZipFile(out) as zf:
        for path, entry in meta.items():
            data = zf.read(path)
            assert entry["size"] == len(data)
            assert entry["sha256"] == hashlib.sha256(data).hexdigest()
    # bridge deps were pinned from backend/requirements.txt, not invented
    reqs = (REPO / "backend" / "requirements.txt").read_text(encoding="utf-8")
    with zipfile.ZipFile(out) as zf:
        bundle_reqs = zf.read("requirements-bridge.txt").decode()
    for line in ("fastapi", "uvicorn", "python-multipart"):
        assert line in bundle_reqs
    # and pinned: every bridge line is an exact version (see backend/constraints.txt)
    for line in bundle_reqs.splitlines():
        if line.strip():
            assert "==" in line, line
    assert "pillow" not in bundle_reqs and "pillow" in reqs  # bridge-only subset


def test_build_bundle_without_wangp_root_records_external(tmp_path):
    out = tmp_path / "bundle.zip"
    bpb.build_bundle(out, version="test2")
    names = _zip_names(out)
    assert not any(n.startswith("WanGP/") for n in names)
    manifest = _manifest(out)
    assert manifest["wangp"]["embedded"] is False
    assert manifest["pip_requirements"] == ["requirements-bridge.txt"]
    (ext,) = manifest["external"]
    assert ext["name"] == "WanGP"
    assert ext["url"] == ("https://codeload.github.com/deepbeepmeep/WanGP"
                          "/zip/refs/heads/main")
    assert ext["dest"] == "WanGP.zip" and ext["extract_to"] == "WanGP"
    assert "sha256" in ext  # honestly null (upstream archives are per-ref)


def test_build_bundle_refuses_overwrite_without_force(tmp_path, capsys):
    out = tmp_path / "bundle.zip"
    bpb.build_bundle(out, version="v1")
    with pytest.raises(FileExistsError):
        bpb.build_bundle(out, version="v1")
    assert bpb.main(["--out", str(out), "--version", "v1"]) == 1
    assert "already exists" in capsys.readouterr().err
    assert bpb.main(["--out", str(out), "--version", "v1", "--force"]) == 0


def _extract(bundle: Path, dest: Path) -> Path:
    dest.mkdir(parents=True)
    with zipfile.ZipFile(bundle) as zf:
        zf.extractall(dest)
    return dest


def test_installer_verify_detects_tamper(tmp_path):
    wan = _fake_wangp(tmp_path)
    bundle = tmp_path / "bundle.zip"
    bpb.build_bundle(bundle, wangp_root=wan, version="v1")
    extracted = _extract(bundle, tmp_path / "extracted")

    manifest = ipb.load_manifest(extracted)
    assert ipb.verify_bundle(extracted, manifest) == []

    (extracted / "WanGP" / "wgp.py").write_text("TAMPERED\n")
    problems = ipb.verify_bundle(extracted, manifest)
    assert any("WanGP/wgp.py" in p for p in problems)

    # main() refuses to install a tampered bundle (exit 2)
    assert ipb.main(["--bundle-dir", str(extracted), "--skip-deps"]) == 2


def test_installer_fetches_external_via_single_download(tmp_path):
    # upstream-style artifact: one zip with a single top-level folder
    artifact = tmp_path / "WanGP-main.zip"
    with zipfile.ZipFile(artifact, "w") as zf:
        zf.writestr("WanGP-main/wgp.py", "WAN = True\n")
        zf.writestr("WanGP-main/requirements.txt", "# stub\n")
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    (bundle_dir / "manifest.json").write_text(json.dumps({
        "name": "wangp-pipeline-bundle", "version": "t",
        "files": [],
        "external": [{"name": "WanGP", "url": artifact.as_uri(),
                      "dest": "WanGP.zip", "extract_to": "WanGP",
                      "sha256": ipb._sha256(artifact)}],
        "pip_requirements": [], "entrypoints": {}, "notes": [],
    }))

    # dry-run changes nothing
    assert ipb.main(["--bundle-dir", str(bundle_dir), "--dry-run"]) == 0
    assert not (bundle_dir / "WanGP").exists()

    # real install: downloads the one artifact and extracts it (top folder stripped)
    assert ipb.main(["--bundle-dir", str(bundle_dir), "--skip-deps"]) == 0
    assert (bundle_dir / "WanGP" / "wgp.py").read_text() == "WAN = True\n"

    # re-run is a no-op success (already present)
    assert ipb.main(["--bundle-dir", str(bundle_dir), "--skip-deps"]) == 0


def test_installer_missing_manifest_is_clean_error(tmp_path, capsys):
    assert ipb.main(["--bundle-dir", str(tmp_path / "nope"), "--skip-deps"]) == 1
    assert "manifest.json" in capsys.readouterr().err


def test_release_workflow_attaches_pipeline_bundle():
    text = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "build_pipeline_bundle.py" in text
    assert "wangp-pipeline-bundle-" in text
    assert "deepbeepmeep/WanGP" in text
