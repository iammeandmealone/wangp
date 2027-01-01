"""Website credentials panel: save/apply/status without leaking secrets.

Run: python -m pytest tests/test_credentials.py -q
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

from fastapi.testclient import TestClient  # noqa: E402
from app import config  # noqa: E402
from app.main import app  # noqa: E402

_KEYS = [
    "WANGP_MODE",
    "WANGP_COLAB_URL",
    "WANGP_COLAB_TOKEN",
    "ORIS_LLM_API_KEY",
    "ANTWAN_LLM_API_KEY",
    "ORIS_LLM_MODEL",
    "ANTWAN_LLM_MODEL",
    "ORIS_LLM_BASE_URL",
    "ANTWAN_LLM_BASE_URL",
    "ORIS_LLM_FALLBACK_MODEL",
    "ANTWAN_LLM_FALLBACK_MODEL",
]


@pytest.fixture(autouse=True)
def _clean_credentials():
    path = Path(config.DATA_DIR) / "credentials.json"
    original = {k: getattr(config, k) for k in _KEYS}
    path.unlink(missing_ok=True)
    config.WANGP_MODE = "live"
    config.WANGP_COLAB_URL = ""
    config.WANGP_COLAB_TOKEN = ""
    config.ORIS_LLM_API_KEY = ""
    config.ANTWAN_LLM_API_KEY = ""
    config.ORIS_LLM_MODEL = ""
    config.ANTWAN_LLM_MODEL = ""
    config.ORIS_LLM_FALLBACK_MODEL = "gpt-4o-mini"
    config.ANTWAN_LLM_FALLBACK_MODEL = "gpt-4o-mini"
    config.ORIS_LLM_BASE_URL = "https://api.openai.com/v1"
    config.ANTWAN_LLM_BASE_URL = config.ORIS_LLM_BASE_URL
    yield
    path.unlink(missing_ok=True)
    for k, v in original.items():
        setattr(config, k, v)


def test_credentials_roundtrip_without_leaking_secrets():
    with TestClient(app) as client:
        r = client.post(
            "/api/credentials",
            json={
                "mode": "colab",
                "colab_url": "https://wangp-colab.example.ts.net/",
                "colab_token": "tok-secret-123",
                "llm_api_key": "sk-secret-456",
            },
        )
        assert r.status_code == 200, r.text
        # secrets are never returned — not in save responses, not in status
        assert "tok-secret-123" not in r.text and "sk-secret-456" not in r.text
        st = r.json()
        assert (
            st["mode"] == "colab"
            and st["colab_url_set"]
            and st["colab_token_set"]
            and st["llm_key_set"]
        )
        assert st["colab_url"] == "https://wangp-colab.example.ts.net"
        # applied live to config (no restart), standard model when only a key is given
        assert config.WANGP_MODE == "colab"
        assert config.WANGP_COLAB_TOKEN == "tok-secret-123"
        assert config.ORIS_LLM_MODEL == config.ORIS_LLM_MODEL_DEFAULT

        # empty password fields keep the saved secrets
        r2 = client.post(
            "/api/credentials",
            json={
                "colab_url": "https://wangp-colab.example.ts.net",
                "colab_token": "",
                "llm_api_key": "",
            },
        )
        assert r2.json()["colab_token_set"] and r2.json()["llm_key_set"]

        # persistence: server-side file only, owner-readable
        path = Path(config.DATA_DIR) / "credentials.json"
        assert path.exists()
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o600
        assert "tok-secret-123" not in client.get("/api/credentials").text

        # clear flags remove saved secrets from storage AND live config
        r3 = client.post(
            "/api/credentials", json={"clear_colab_token": True, "clear_llm_key": True}
        )
        st3 = r3.json()
        assert not st3["colab_token_set"] and not st3["llm_key_set"]
        assert config.WANGP_COLAB_TOKEN == "" and config.ORIS_LLM_API_KEY == ""


def test_credentials_fallback_model_field():
    """The LLM chain's fallback model is panel-editable like the primary."""
    with TestClient(app) as client:
        r = client.post(
            "/api/credentials",
            json={
                "llm_api_key": "sk-x",
                "llm_model": "good-primary",
                "llm_fallback_model": "cheap-fallback",
            },
        )
        assert r.status_code == 200, r.text
        st = r.json()
        assert (
            st["llm_model"] == "good-primary"
            and st["llm_fallback_model"] == "cheap-fallback"
        )
        assert config.ORIS_LLM_FALLBACK_MODEL == "cheap-fallback"
        assert config.ANTWAN_LLM_FALLBACK_MODEL == "cheap-fallback"
        # clearing the fallback field removes the saved override
        r2 = client.post("/api/credentials", json={"llm_fallback_model": ""})
        assert "llm_fallback_model" not in r2.json()["saved"]


def test_colab_bridge_test_reports_gpu(monkeypatch):
    """test-colab passes the bridge's GPU diagnostics through to the panel."""
    import json as _json
    from app import credentials as creds

    config.WANGP_COLAB_URL = "https://bridge.example.com"
    payload = {
        "wan_found": True,
        "wan_root": "/content/WanGP",
        "auth_required": True,
        "gpu": "NVIDIA L4",
        "cuda": True,
        "jobs": 2,
    }

    class _Resp:
        def read(self, _n=-1):
            return _json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        creds.urllib.request, "urlopen", lambda req, timeout=15: _Resp()
    )
    out = creds.test_colab_bridge()
    assert out["ok"] is True and out["wan_found"] is True
    assert out["gpu"] == "NVIDIA L4" and out["cuda"] is True and out["jobs"] == 2


def test_credentials_validation_and_colab_test_without_url():
    with TestClient(app) as client:
        assert client.post("/api/credentials", json={"mode": "nope"}).status_code == 422
        t = client.post("/api/credentials/test-colab").json()
        assert t["ok"] is False and "No Colab bridge URL" in t["error"]


def test_save_credentials_is_atomic_and_leaves_no_tmp():
    import json
    from app import credentials as creds

    with TestClient(app) as client:
        r = client.post(
            "/api/credentials",
            json={
                "mode": "colab",
                "colab_url": "https://wangp-colab.example.ts.net",
                "colab_token": "tok123",
            },
        )
        assert r.status_code == 200, r.text
    path = creds.credentials_path()
    data = json.loads(path.read_text(encoding="utf-8"))  # valid, complete JSON
    assert data["colab_token"] == "tok123" and data["mode"] == "colab"
    assert not list(path.parent.glob("*.tmp"))  # the rename consumed the temp file
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


def test_credentials_get_requires_key_when_configured(monkeypatch):
    """Status discloses infra detail (bridge URL, model config): when the
    studio access key is set, the GET must be gated like the write routes."""
    monkeypatch.setattr(config, "API_KEY", "test-secret")
    with TestClient(app) as client:
        assert client.get("/api/credentials").status_code == 401
        assert (
            client.get("/api/credentials", headers={"X-API-Key": "wrong"}).status_code
            == 401
        )
        assert (
            client.get(
                "/api/credentials", headers={"X-API-Key": "test-secret"}
            ).status_code
            == 200
        )


def test_credentials_reject_overlong_fields_without_saving():
    with TestClient(app) as client:
        r = client.post("/api/credentials", json={"colab_token": "t" * 5000})
        assert r.status_code == 422
        r2 = client.post("/api/credentials", json={"tela_vram_budget": "x" * 200})
        assert r2.status_code == 422
        # nothing was written by the rejected saves
        assert not client.get("/api/credentials").json()["colab_token_set"]
        assert "tela_vram_budget" not in client.get("/api/credentials").json()["saved"]


def test_colab_bridge_test_distinguishes_non_json_reply(monkeypatch):
    import json as _json  # noqa: F401  (kept for symmetry with the fake above)
    from app import credentials as creds

    config.WANGP_COLAB_URL = "https://bridge.example.com"

    class _BadResp:
        def read(self, _n=-1):
            return b"this is not json"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        creds.urllib.request, "urlopen", lambda req, timeout=15: _BadResp()
    )
    out = creds.test_colab_bridge()
    # the bridge answered (reachable) but said nothing intelligible — that
    # is not the same failure as the notebook being down
    assert out["ok"] is False and out["reachable"] is True
    assert "not valid JSON" in out["error"]


def test_credentials_file_is_never_world_readable_during_write(monkeypatch, tmp_path):
    """The secrets file must be 0600 from its first byte, not after a chmod.
    Also covers a stale world-readable temp file left by an earlier crash."""
    import os as _os

    if _os.name != "posix":
        pytest.skip("POSIX permission bits")
    from app import credentials as creds

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    stale = tmp_path / "credentials.json.tmp"
    stale.write_text("old")
    _os.chmod(stale, 0o644)

    modes_seen = []
    real_open = _os.open

    def spy_open(path, flags, mode=0o777, *a, **k):
        fd = real_open(path, flags, mode, *a, **k)
        if str(path).endswith("credentials.json.tmp"):
            modes_seen.append(_os.stat(fd).st_mode & 0o777)
        return fd

    monkeypatch.setattr(creds.os, "open", spy_open)
    creds._save_credentials({"llm_model": "gpt-4o", "colab_token": "tok"})

    assert modes_seen and all(m == 0o600 for m in modes_seen)
    assert (tmp_path / "credentials.json").stat().st_mode & 0o777 == 0o600
