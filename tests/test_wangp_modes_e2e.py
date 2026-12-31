"""WanGP integration verification inside Antwan (no GPU / real checkout needed).

Proves the studio's pipeline wiring end to end per mode:
- cli: a stub WanGP checkout (wgp.py implementing the --process contract)
  runs a real job API -> queue -> CliPipeline -> output file.
- api: a stub shared.api (WanGP's documented in-process API) likewise.
- colab/tela unconfigured: jobs fail fast with errors naming the missing
  URL/binary, and the studio keeps answering health checks afterwards.
- /api/health reports mode, wangp_found and tela state truthfully.

Real-checkout settings validation remains tests/test_wangp_dryrun.py
(skipped without WANGP_ROOT); real generation needs CUDA + weights.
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

import app.config as config  # noqa: E402
from app.main import app  # noqa: E402

STUB_WGP = """
import sys
from pathlib import Path

args = sys.argv[1:]
out = Path(args[args.index("--output-dir") + 1])
out.mkdir(parents=True, exist_ok=True)
print("[1/2] stub wan rendering", flush=True)
(out / "stub-output.mp4").write_bytes(b"\\x00\\x00\\x00\\x18ftypmp42stub")
print("[2/2] done", flush=True)
"""

STUB_API = """
from pathlib import Path


class _Result:
    success = True
    cancelled = False
    errors = []

    def __init__(self, files):
        self.generated_files = files


class _Job:
    def __init__(self, files):
        self._files = files

    def result(self, timeout=None):
        return _Result(self._files)

    def cancel(self):
        pass


class _Session:
    def __init__(self, output_dir):
        self.output_dir = Path(output_dir)

    def get_default_settings(self, model_type):
        return {}

    def submit_task(self, settings, callbacks=None):
        f = self.output_dir / "api-stub-output.mp4"
        f.write_bytes(b"\\x00\\x00\\x00\\x18ftypmp42stub")
        return _Job([str(f)])


def init(root=None, output_dir=None, callbacks=None, cli_args=None, console_output=True):
    return _Session(output_dir)
"""


def _wait_terminal(client, job_id, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(0.25)
    raise AssertionError(f"job {job_id} never reached a terminal state")


def _stub_checkout(tmp_path):
    root = tmp_path / "WanGP"
    (root / "shared").mkdir(parents=True)
    (root / "wgp.py").write_text(STUB_WGP, encoding="utf-8")
    (root / "shared" / "__init__.py").write_text("", encoding="utf-8")
    (root / "shared" / "api.py").write_text(STUB_API, encoding="utf-8")
    return root


def test_health_reports_wangp_mode_and_tela_state(monkeypatch, tmp_path):
    root = _stub_checkout(tmp_path)
    monkeypatch.setattr(config, "WANGP_MODE", "cli")
    monkeypatch.setattr(config, "WANGP_ROOT", root)
    with TestClient(app) as client:
        body = client.get("/api/health").json()
        assert body["mode"] == "cli"
        assert body["wangp_found"] is True  # stub wgp.py present
        assert body["queue"]["workers_alive"] >= 1  # lifespan pool started
        tela = body["tela"]
        assert isinstance(tela, dict) and "found" in tela and "checkpoints" in tela

        monkeypatch.setattr(config, "WANGP_ROOT", tmp_path / "missing")
        assert client.get("/api/health").json()["wangp_found"] is False


def test_cli_mode_job_succeeds_with_stub_checkout(monkeypatch, tmp_path):
    root = _stub_checkout(tmp_path)
    monkeypatch.setattr(config, "WANGP_MODE", "cli")
    monkeypatch.setattr(config, "WANGP_ROOT", root)
    monkeypatch.setattr(config, "WANGP_PYTHON", sys.executable)
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs", data={"mode": "text_to_video", "prompt": "cli stub cat"}
        )
        assert r.status_code in (200, 201), r.text
        job = _wait_terminal(client, r.json()["id"])
        assert job["status"] == "succeeded", job.get("error")
        names = job.get("output_names") or []
        assert any(n.endswith(".mp4") for n in names), job
        got = client.get(f"/api/jobs/{job['id']}/files/{names[0]}")
        assert got.status_code == 200 and len(got.content) > 0


def test_api_mode_job_succeeds_with_stub_shared_api(monkeypatch, tmp_path):
    root = _stub_checkout(tmp_path)
    monkeypatch.setattr(config, "WANGP_MODE", "api")
    monkeypatch.setattr(config, "WANGP_ROOT", root)
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs", data={"mode": "text_to_video", "prompt": "api stub cat"}
        )
        assert r.status_code in (200, 201), r.text
        job = _wait_terminal(client, r.json()["id"])
        assert job["status"] == "succeeded", job.get("error")
        names = job.get("output_names") or []
        assert any(n.endswith(".mp4") for n in names), job


def test_colab_mode_without_bridge_fails_clearly(monkeypatch):
    monkeypatch.setattr(config, "WANGP_MODE", "colab")
    monkeypatch.setattr(config, "WANGP_COLAB_URL", "")
    monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", "")
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs", data={"mode": "text_to_video", "prompt": "colab nowhere"}
        )
        assert r.status_code in (200, 201), r.text
        job = _wait_terminal(client, r.json()["id"])
        assert job["status"] == "failed"
        err = (job.get("error") or "").lower()
        assert "colab" in err and ("url" in err or "unreachable" in err), job
        # the studio is still alive and answering after the failed job
        assert client.get("/api/health").status_code == 200


def test_tela_mode_without_binary_fails_clearly(monkeypatch, tmp_path):
    # checkpoint resolution runs before the binary check, so give it a
    # resolvable (fake, empty) checkpoint via advanced settings first
    import json

    fake_ckpt = tmp_path / "fake.safetensors"
    fake_ckpt.write_bytes(b"")
    monkeypatch.setattr(config, "WANGP_MODE", "tela")
    monkeypatch.setattr(config, "TELA_BIN", "/nonexistent/tela-bin-xyz")
    with TestClient(app) as client:
        r = client.post(
            "/api/jobs",
            data={
                "mode": "text_to_video",
                "prompt": "tela nowhere",
                "settings": json.dumps({"tela_checkpoint": str(fake_ckpt)}),
            },
        )
        assert r.status_code in (200, 201), r.text
        job = _wait_terminal(client, r.json()["id"])
        assert job["status"] == "failed"
        err = (job.get("error") or "").lower()
        assert "tela" in err and "not found" in err, job
        assert client.get("/api/health").status_code == 200
