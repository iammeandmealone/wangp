"""Colab GPU bridge tests — real code end to end over real HTTP:
our ColabPipeline client -> the real bridge (colab/wangp_colab_bridge.py,
run as a subprocess) -> wgp.py --process. The only stand-in is wgp.py
itself (a tiny script implementing WanGP's documented CLI contract),
because real WanGP needs a GPU this sandbox doesn't have. No Google
credentials needed: the bridge is reached at its local URL with a token.
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "colab"))

from fastapi.testclient import TestClient  # noqa: E402
import app.config as config  # noqa: E402
from app.pipeline import ColabPipeline, PipelineError  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BRIDGE_SCRIPT = ROOT / "colab" / "wangp_colab_bridge.py"

# Minimal wgp.py implementing WanGP's documented headless contract:
#   python wgp.py --process settings.json --output-dir OUT
# printing [x/y] progress lines; creates one output derived from settings.
STUB_WGP = '''
import json, shutil, sys
from pathlib import Path

def main():
    args = sys.argv[1:]
    settings = json.loads(Path(args[args.index("--process") + 1]).read_text())
    out = Path(args[args.index("--output-dir") + 1])
    out.mkdir(parents=True, exist_ok=True)
    print("[1/2] stub wan working", flush=True)
    guide, start = settings.get("video_guide"), settings.get("image_start")
    if guide and Path(guide).exists():
        dest = out / ("recreated_stub" + Path(guide).suffix)
        shutil.copyfile(guide, dest)
    elif start and Path(start).exists():
        dest = out / "animated_stub.mp4"
        dest.write_bytes(Path(start).read_bytes())
    else:
        dest = out / "generated_stub.mp4"
        dest.write_bytes(b"stub-wan output prompt=" + str(settings.get("prompt", "")).encode())
    print("[2/2] done", flush=True)

main()
'''


def _tiny_mp4(path: Path) -> bytes:
    from imageio_ffmpeg import get_ffmpeg_exe
    subprocess.run([get_ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
                    "color=c=red:s=160x90:d=0.5:r=12", "-pix_fmt", "yuv420p", str(path)],
                   check=True, capture_output=True)
    return path.read_bytes()


def _write_stub_wan(tmp_path: Path) -> Path:
    wan_root = tmp_path / "WanGP"
    wan_root.mkdir(parents=True, exist_ok=True)
    (wan_root / "wgp.py").write_text(STUB_WGP, encoding="utf-8")
    return wan_root


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _RunningBridge:
    """The real bridge as a subprocess on a local port (like in Colab)."""

    def __init__(self, tmp_path: Path, token: str = "sekrit", with_wan: bool = True):
        self.wan_root = _write_stub_wan(tmp_path) if with_wan else tmp_path / "WanGP-missing"
        self.wan_root.mkdir(parents=True, exist_ok=True)
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.token = token
        env = {**os.environ, "BRIDGE_TOKEN": token}
        self.log = open(tmp_path / "bridge.log", "wb")
        self.proc = subprocess.Popen(
            [sys.executable, str(BRIDGE_SCRIPT), "--wan-root", str(self.wan_root),
             "--data-dir", str(tmp_path / "bridge_data"), "--port", str(self.port)],
            env=env, stdout=self.log, stderr=subprocess.STDOUT)
        deadline = time.time() + 20
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"bridge exited early rc={self.proc.returncode}; see {self.log.name}")
            try:
                req = urllib.request.Request(self.url + "/bridge/health",
                                             headers={"X-Bridge-Token": token})
                with urllib.request.urlopen(req, timeout=2) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("bridge did not become healthy in time")

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()
        self.log.close()


def _job(mode="video_recreate"):
    return {"id": "a" * 32, "mode": mode, "prompt": "rainy neon night",
            "negative_prompt": "", "model_type": "vace_14B", "resolution": "832x480",
            "video_length": 81, "num_inference_steps": 30, "seed": -1, "settings": {}}


def test_colab_pipeline_against_real_bridge(monkeypatch, tmp_path):
    bridge = _RunningBridge(tmp_path)
    try:
        monkeypatch.setattr(config, "WANGP_COLAB_URL", bridge.url)
        monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", bridge.token)
        monkeypatch.setattr(config, "WANGP_COLAB_POLL_SECONDS", 0.2)
        ref_bytes = _tiny_mp4(tmp_path / "ref.mp4")
        progress: list[tuple[int, str]] = []
        outputs = ColabPipeline().run(_job(), [tmp_path / "ref.mp4"], tmp_path / "out",
                                      lambda p, s: progress.append((p, s)), lambda: False)
        # stub wgp.py found the rewritten video_guide path (bridge-side copy of
        # the upload) and produced its output; client downloaded it verbatim.
        assert [o.name for o in outputs] == ["recreated_stub.mp4"]
        assert outputs[0].read_bytes() == ref_bytes
        assert progress[-1][0] == 100
    finally:
        bridge.stop()


def test_colab_pipeline_needs_url_and_reachable_bridge(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WANGP_COLAB_URL", "")
    monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", "")
    try:
        ColabPipeline().run(_job("text_to_video"), [], tmp_path, lambda p, s: None, lambda: False)
        raise AssertionError("expected PipelineError for missing WANGP_COLAB_URL")
    except PipelineError as e:
        assert "WANGP_COLAB_URL" in str(e)

    monkeypatch.setattr(config, "WANGP_COLAB_URL", "http://127.0.0.1:9")
    try:
        ColabPipeline().run(_job("text_to_video"), [], tmp_path, lambda p, s: None, lambda: False)
        raise AssertionError("expected PipelineError for unreachable bridge")
    except PipelineError as e:
        assert "unreachable" in str(e)


def test_colab_pipeline_reports_missing_wan_on_bridge(monkeypatch, tmp_path):
    bridge = _RunningBridge(tmp_path, with_wan=False)
    try:
        monkeypatch.setattr(config, "WANGP_COLAB_URL", bridge.url)
        monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", bridge.token)
        monkeypatch.setattr(config, "WANGP_COLAB_POLL_SECONDS", 0.2)
        try:
            ColabPipeline().run(_job("text_to_video"), [], tmp_path / "out",
                                lambda p, s: None, lambda: False)
            raise AssertionError("expected PipelineError for missing WanGP on bridge")
        except PipelineError as e:
            assert "WanGP was not found" in str(e)
    finally:
        bridge.stop()


def test_colab_bridge_auth_and_health(tmp_path):
    import wangp_colab_bridge as bridge

    wan_root = _write_stub_wan(tmp_path)
    client = TestClient(bridge.create_app(wan_root=str(wan_root),
                                          data_dir=str(tmp_path / "bridge_data2"), token="tok"))
    r = client.post("/bridge/jobs", data={"settings": "{}"}, files=[])
    assert r.status_code == 401, r.text  # no token -> rejected
    # health is public diagnostics (reachable? WanGP present? auth needed?)
    health = client.get("/bridge/health").json()
    assert health["ok"] is True and health["wan_found"] is True and health["auth_required"] is True
    # GPU diagnostics for the website's Test button (None off-GPU is fine)
    assert "gpu" in health and "cuda" in health


def test_colab_notebook_is_the_easy_path():
    """The notebook ends in one READY box (URL+token to paste), generates its
    token if unset, replaces bridge/tunnel on re-run, and verifies the public
    tunnel — the whole flow should need no editing or guessing."""
    import json as _json
    nb_path = Path(__file__).resolve().parents[1] / "colab" / "WanGP_Colab.ipynb"
    nb = _json.loads(nb_path.read_text(encoding="utf-8"))
    cells = ["".join(c.get("source", [])) for c in nb["cells"]]
    whole = "\n".join(cells)
    assert any("READY" in c and "Colab bridge URL" in c and "Colab bridge token" in c for c in cells)
    assert "ANTWAN_SITE_URL" in cells[-1]
    assert "secrets.token_urlsafe" in whole          # token auto-generated if unset
    assert "pkill -f wangp_colab_bridge.py" in whole  # re-running a cell replaces the bridge
    assert "pkill -f '[c]loudflared tunnel'" in whole  # ...and the tunnel (bracketed: never kills its own shell)
    assert "public (tunnel) health" in whole         # end-to-end check through the tunnel
    assert '"gpu": gpu' in cells[3]                   # embedded bridge matches the repo bridge
    assert '"=" * 48' in whole                       # short copy-friendly READY box
