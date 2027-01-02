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
STUB_WGP = """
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
"""


def _tiny_mp4(path: Path) -> bytes:
    from imageio_ffmpeg import get_ffmpeg_exe

    subprocess.run(
        [
            get_ffmpeg_exe(),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=160x90:d=0.5:r=12",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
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
        self.wan_root = (
            _write_stub_wan(tmp_path) if with_wan else tmp_path / "WanGP-missing"
        )
        self.wan_root.mkdir(parents=True, exist_ok=True)
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.token = token
        env = {**os.environ, "BRIDGE_TOKEN": token}
        self.log = open(tmp_path / "bridge.log", "wb")
        self.proc = subprocess.Popen(
            [
                sys.executable,
                str(BRIDGE_SCRIPT),
                "--wan-root",
                str(self.wan_root),
                "--data-dir",
                str(tmp_path / "bridge_data"),
                "--port",
                str(self.port),
            ],
            env=env,
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 20
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"bridge exited early rc={self.proc.returncode}; see {self.log.name}"
                )
            try:
                req = urllib.request.Request(
                    self.url + "/bridge/health", headers={"X-Bridge-Token": token}
                )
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
    return {
        "id": "a" * 32,
        "mode": mode,
        "prompt": "rainy neon night",
        "negative_prompt": "",
        "model_type": "vace_14B",
        "resolution": "832x480",
        "video_length": 81,
        "num_inference_steps": 30,
        "seed": -1,
        "settings": {},
    }


def test_colab_pipeline_against_real_bridge(monkeypatch, tmp_path):
    bridge = _RunningBridge(tmp_path)
    try:
        monkeypatch.setattr(config, "WANGP_COLAB_URL", bridge.url)
        monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", bridge.token)
        monkeypatch.setattr(config, "WANGP_COLAB_POLL_SECONDS", 0.2)
        ref_bytes = _tiny_mp4(tmp_path / "ref.mp4")
        progress: list[tuple[int, str]] = []
        outputs = ColabPipeline().run(
            _job(),
            [tmp_path / "ref.mp4"],
            tmp_path / "out",
            lambda p, s: progress.append((p, s)),
            lambda: False,
        )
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
        ColabPipeline().run(
            _job("text_to_video"), [], tmp_path, lambda p, s: None, lambda: False
        )
        raise AssertionError("expected PipelineError for missing WANGP_COLAB_URL")
    except PipelineError as e:
        assert "WANGP_COLAB_URL" in str(e)

    monkeypatch.setattr(config, "WANGP_COLAB_URL", "http://127.0.0.1:9")
    try:
        ColabPipeline().run(
            _job("text_to_video"), [], tmp_path, lambda p, s: None, lambda: False
        )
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
            ColabPipeline().run(
                _job("text_to_video"),
                [],
                tmp_path / "out",
                lambda p, s: None,
                lambda: False,
            )
            raise AssertionError("expected PipelineError for missing WanGP on bridge")
        except PipelineError as e:
            assert "WanGP was not found" in str(e)
    finally:
        bridge.stop()


def test_colab_bridge_auth_and_health(tmp_path):
    import wangp_colab_bridge as bridge

    wan_root = _write_stub_wan(tmp_path)
    client = TestClient(
        bridge.create_app(
            wan_root=str(wan_root), data_dir=str(tmp_path / "bridge_data2"), token="tok"
        )
    )
    r = client.post("/bridge/jobs", data={"settings": "{}"}, files=[])
    assert r.status_code == 401, r.text  # no token -> rejected
    # health is public diagnostics (reachable? WanGP present? auth needed?)
    health = client.get("/bridge/health").json()
    assert (
        health["ok"] is True
        and health["wan_found"] is True
        and health["auth_required"] is True
    )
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
    assert any(
        "READY" in c and "Colab bridge URL" in c and "Colab bridge token" in c
        for c in cells
    )
    assert "ANTWAN_SITE_URL" in cells[-1]
    assert "secrets.token_urlsafe" in whole  # token auto-generated if unset
    assert (
        "pkill -f '[p]ython.*wangp_colab_bridge[.]py'" in whole
    )  # re-running a cell replaces the bridge (bracketed: never kills its own shell)
    assert "pkill -x tailscaled" in whole  # tunnel daemon replaced on re-run (exact name)
    assert "public (tunnel) health" in whole  # end-to-end check through the tunnel
    # Tunneling is Tailscale Funnel only (key from Colab Secrets); the old
    # providers must not creep back. (Names concatenated: grep-clean check.)
    assert ("local" + "tunnel") not in whole.lower()
    assert ("loca" + ".lt") not in whole
    assert ("open" + "tunnel") not in whole.lower()
    assert "cloud" + "flare" not in whole.lower()
    assert ("ng" + "rok") not in whole.lower()
    assert "_open_tailscale" in whole and "TAILSCALE_AUTHKEY" in whole
    assert "tailscale funnel" in whole.lower() and "wangp-colab" in whole
    assert "8443" in whole and "10000" in whole  # Funnel ports for Ollama / hosted site
    # optional tela install cell (GPU-gated; weights pull is opt-in)
    assert "# 7) OPTIONAL (runs after READY" in whole and "PULL_WEIGHTS" in whole
    # optional tela comes after the READY cell, so it can never delay READY
    assert whole.index("# 8) Verify locally") < whole.index("# 7) OPTIONAL (runs after READY")
    assert "raw.githubusercontent.com/sfumato-ai/tela" in whole
    # tela's installer is pinned to a commit and checked before it runs, never "main"
    assert "/main/install.sh" not in whole
    assert "hashlib.sha1" in whole and "_TELA_INSTALL_BLOB" in whole
    assert "sm_86" in whole and "tela doctor" in whole
    assert (
        "import os, re, secrets, shutil, subprocess, time, urllib.request" in whole
    )  # _healthy's urllib
    bridge_cell = next(c for c in cells if "%%writefile /content/wangp_colab_bridge.py" in c)
    assert '"gpu": gpu' in bridge_cell  # embedded bridge matches the repo bridge
    assert '"=" * 48' in whole  # short copy-friendly READY box


SLEEP_WGP = """
import json, sys, time
from pathlib import Path

args = sys.argv[1:]
settings = json.loads(Path(args[args.index("--process") + 1]).read_text())
out = Path(args[args.index("--output-dir") + 1])
out.mkdir(parents=True, exist_ok=True)
if settings.get("sleep"):
    time.sleep(30)
(out / "generated_stub.mp4").write_bytes(b"done")
print("[1/1] done", flush=True)
"""

SPAWN_WGP = """
import json, subprocess, sys, time
from pathlib import Path
args = sys.argv[1:]
settings = json.loads(Path(args[args.index("--process") + 1]).read_text())
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
Path(settings["child_pid_file"]).write_text(str(child.pid))
print("[1/2] spawned child, working", flush=True)
time.sleep(120)
"""

EXIT_WGP = """
import json, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
settings = json.loads(Path(args[args.index("--process") + 1]).read_text())
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
Path(settings["child_pid_file"]).write_text(str(child.pid))
out = Path(args[args.index("--output-dir") + 1])
out.mkdir(parents=True, exist_ok=True)
(out / "generated_stub.mp4").write_bytes(b"done")
print("[1/1] done", flush=True)
"""

_BRIDGE_HDR = {"X-Bridge-Token": "t"}


def _bridge_client(tmp_path, wgp_text=STUB_WGP, **kw):
    import wangp_colab_bridge as bridge_mod

    wan = tmp_path / "WanGP"
    wan.mkdir(parents=True, exist_ok=True)
    (wan / "wgp.py").write_text(wgp_text, encoding="utf-8")
    data = tmp_path / "bridge_data"
    app = bridge_mod.create_app(wan_root=str(wan), data_dir=str(data), token="t", **kw)
    return TestClient(app), data


def _submit(client, settings=None, files=None):
    return client.post(
        "/bridge/jobs",
        data={
            "settings": json.dumps(
                settings if settings is not None else {"prompt": "x"}
            )
        },
        files=files or [],
        headers=_BRIDGE_HDR,
    )


def _job_dirs(data: Path):
    jobs_dir = data / "jobs"
    return list(jobs_dir.iterdir()) if jobs_dir.exists() else []


def test_bridge_rejects_oversize_upload_and_cleans_up(tmp_path):
    client, data = _bridge_client(tmp_path, max_upload_mb=0.001)  # ~1 KiB total
    r = _submit(client, files=[("files", ("a.png", b"x" * 3000, "image/png"))])
    assert r.status_code == 413, r.text
    assert _job_dirs(data) == []  # rejected submission leaves nothing behind


def _pid_alive(pid: int) -> bool:
    """True if pid exists and is not a zombie (an orphaned zombie is dead
    for our purposes: it holds no GPU, no pipes, nothing)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return stat.rsplit(") ", 1)[-1][0] != "Z"
    except Exception:
        return True


def _wait_child_dead(pid: int, timeout=10) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _pid_alive(pid):
            return
        time.sleep(0.1)
    raise AssertionError(f"child {pid} survived bridge process-group stop")


def _wait_status(client, job_id, want, timeout=20):
    deadline = time.time() + timeout
    st = {}
    while time.time() < deadline:
        st = client.get(f"/bridge/jobs/{job_id}", headers=_BRIDGE_HDR).json()
        if st["status"] in want:
            return st
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} never reached {want}: {st}")


def test_bridge_cancel_kills_wan_child_processes(tmp_path):
    """Cancel must kill WanGP's whole process group, not just wgp.py:
    a surviving child keeps the GPU (and the stdout pipe) hostage."""
    client, _data = _bridge_client(tmp_path, wgp_text=SPAWN_WGP)
    pid_file = tmp_path / "child.pid"
    r = _submit(client, settings={"child_pid_file": str(pid_file)})
    assert r.status_code == 201, r.text
    job_id = r.json()["job_id"]
    deadline = time.time() + 15
    while time.time() < deadline and not pid_file.exists():
        time.sleep(0.1)
    child_pid = int(pid_file.read_text().strip())
    assert _pid_alive(child_pid)  # the grandchild is running alongside WanGP

    r = client.post(f"/bridge/jobs/{job_id}/cancel", headers=_BRIDGE_HDR)
    assert r.status_code == 200, r.text
    _wait_status(client, job_id, {"cancelled", "failed"})
    _wait_child_dead(child_pid)


def test_bridge_leader_exit_with_lingering_child_still_finishes(tmp_path):
    """wgp.py exits 0 while its child (inheriting stdout) lives on: the
    reader never sees EOF, so the bridge must finish from the leader's
    exit — and sweep the child — instead of hanging until timeout."""
    client, _data = _bridge_client(tmp_path, wgp_text=EXIT_WGP)
    pid_file = tmp_path / "child.pid"
    r = _submit(client, settings={"child_pid_file": str(pid_file)})
    assert r.status_code == 201, r.text
    job_id = r.json()["job_id"]
    st = _wait_status(client, job_id, {"succeeded"}, timeout=20)
    assert st["outputs"], st
    child_pid = int(pid_file.read_text().strip())
    _wait_child_dead(child_pid)


def test_bridge_rejects_oversize_body_before_parsing(tmp_path):
    # The pre-parse gate: a Content-Length beyond upload+settings budgets
    # is refused before Starlette spools the multipart body to disk (the
    # handler streaming cap alone would only fire after the spool landed).
    client, data = _bridge_client(
        tmp_path, max_upload_mb=0.001, max_settings_chars=100
    )  # limit ~1 MiB of framing slack over ~1 KiB of payload budget
    r = _submit(
        client,
        files=[("files", ("a.png", b"x" * (2 * 1024 * 1024), "image/png"))],
    )
    assert r.status_code == 413, r.text
    assert "too large" in r.json()["detail"]
    assert _job_dirs(data) == []


def test_bridge_rejects_chunked_submit_without_content_length(tmp_path):
    # No Content-Length -> no pre-parse bound -> refused. The website
    # adapter always sends one (urllib bytes body); so does curl -F.
    client, data = _bridge_client(tmp_path)

    def gen():
        yield b'--b\r\nContent-Disposition: form-data; name="settings"\r\n\r\n{}\r\n--b--\r\n'

    r = client.post(
        "/bridge/jobs",
        content=gen(),
        headers={**_BRIDGE_HDR, "Content-Type": "multipart/form-data; boundary=b"},
    )
    assert r.status_code == 413, r.text
    assert _job_dirs(data) == []


def test_bridge_submit_within_body_limit_still_works(tmp_path):
    # Settings near their own cap + a small file stay well under the
    # pre-parse limit (upload + settings budgets + framing slack).
    client, _data = _bridge_client(tmp_path, max_upload_mb=0.01)
    r = _submit(
        client,
        settings={"prompt": "x" * 50_000},
        files=[("files", ("a.png", b"tiny", "image/png"))],
    )
    assert r.status_code == 201, r.text


def test_bridge_rejects_too_many_files_and_bad_type(tmp_path):
    client, data = _bridge_client(tmp_path, max_files=1)
    r = _submit(
        client,
        files=[
            ("files", ("a.png", b"x", "image/png")),
            ("files", ("b.png", b"x", "image/png")),
        ],
    )
    assert r.status_code == 422 and "too many files" in r.json()["detail"]
    assert _job_dirs(data) == []

    client2, data2 = _bridge_client(tmp_path / "second")
    r2 = _submit(
        client2, files=[("files", ("evil.exe", b"x", "application/octet-stream"))]
    )
    assert r2.status_code == 422 and "not allowed" in r2.json()["detail"]
    assert _job_dirs(data2) == []


def test_bridge_rejects_oversize_settings(tmp_path):
    client, data = _bridge_client(tmp_path, max_settings_chars=100)
    r = _submit(client, settings={"prompt": "x" * 500})
    assert r.status_code == 413, r.text
    assert _job_dirs(data) == []


def test_bridge_queue_full_returns_429(tmp_path):
    client, _data = _bridge_client(tmp_path / "q", wgp_text=SLEEP_WGP, max_queued=1)
    r1 = _submit(client, settings={"sleep": True})
    assert r1.status_code == 201, r1.text
    job_id = r1.json()["job_id"]
    deadline = time.time() + 15
    while time.time() < deadline:
        st = client.get(f"/bridge/jobs/{job_id}", headers=_BRIDGE_HDR).json()
        if st["status"] == "running":
            break
        time.sleep(0.1)
    assert st["status"] == "running"

    r2 = _submit(client, settings={"prompt": "second"})
    assert r2.status_code == 429 and "queue full" in r2.json()["detail"]

    client.post(f"/bridge/jobs/{job_id}/cancel", headers=_BRIDGE_HDR)
    deadline = time.time() + 15
    while time.time() < deadline:
        st = client.get(f"/bridge/jobs/{job_id}", headers=_BRIDGE_HDR).json()
        if st["status"] in ("failed", "cancelled"):
            break
        time.sleep(0.1)
    assert st["status"] in ("failed", "cancelled")


def test_bridge_main_requires_token_or_warns(monkeypatch, capsys):
    # A bare `python wangp_colab_bridge.py` run must not silently serve an
    # open bridge on the Funnel: --token / BRIDGE_TOKEN must reach the app,
    # and a token-less start must warn loudly (without ever printing secrets).
    import uvicorn

    import wangp_colab_bridge as bridge

    seen: dict = {}

    def fake_create_app(**kw):
        seen.update(kw)
        return object()

    monkeypatch.setattr(bridge, "create_app", fake_create_app)
    monkeypatch.setattr(uvicorn, "run", lambda app, host=None, port=None: None)

    monkeypatch.setenv("BRIDGE_TOKEN", "sekret")
    monkeypatch.setattr(sys, "argv", ["wangp_colab_bridge.py", "--port", "18099"])
    bridge.main()
    assert seen["token"] == "sekret"
    assert "sekret" not in capsys.readouterr().err

    monkeypatch.delenv("BRIDGE_TOKEN")
    monkeypatch.setattr(sys, "argv", ["wangp_colab_bridge.py", "--port", "18099"])
    bridge.main()
    assert seen["token"] == ""
    assert "WITHOUT a bridge token" in capsys.readouterr().err

    monkeypatch.setenv("BRIDGE_TOKEN", "from-env")
    monkeypatch.setattr(sys, "argv", ["wangp_colab_bridge.py", "--token", "from-cli"])
    bridge.main()
    assert seen["token"] == "from-cli"  # explicit flag beats env


def test_colab_pipeline_rejects_too_many_files_locally(monkeypatch, tmp_path):
    # Fail-fast mirror of BRIDGE_MAX_FILES (10): against an unreachable
    # bridge URL, the local cap error (not "unreachable") proves the
    # rejection happens before any network or multipart work.
    monkeypatch.setattr(config, "WANGP_COLAB_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", "")
    files = []
    for i in range(11):
        p = tmp_path / f"in{i}.png"
        p.write_bytes(b"x")
        files.append(p)
    try:
        ColabPipeline().run(
            _job("text_to_video"),
            files,
            tmp_path / "out",
            lambda p, s: None,
            lambda: False,
        )
        raise AssertionError("expected PipelineError for 11 input files")
    except PipelineError as e:
        assert "11 input files" in str(e) and "10-file limit" in str(e)
    # At the cap the local check passes and the run reaches the bridge.
    try:
        ColabPipeline().run(
            _job("text_to_video"),
            files[:10],
            tmp_path / "out",
            lambda p, s: None,
            lambda: False,
        )
        raise AssertionError("expected PipelineError for unreachable bridge")
    except PipelineError as e:
        assert "unreachable" in str(e)


def test_colab_pipeline_rejects_oversize_settings_locally(monkeypatch, tmp_path):
    # Fail-fast mirror of BRIDGE_MAX_SETTINGS_CHARS (1_000_000): the
    # settings are built + serialized locally, so the cap error fires
    # before the health round-trip (URL is unreachable on purpose).
    monkeypatch.setattr(config, "WANGP_COLAB_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(config, "WANGP_COLAB_TOKEN", "")
    job = _job("text_to_video")
    job["prompt"] = "x" * 1_100_000
    try:
        ColabPipeline().run(job, [], tmp_path / "out", lambda p, s: None, lambda: False)
        raise AssertionError("expected PipelineError for oversize settings")
    except PipelineError as e:
        assert "settings are" in str(e) and "1000000-char limit" in str(e)
