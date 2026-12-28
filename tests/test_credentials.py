"""Website credentials panel: save/apply/status without leaking secrets.

Run: python -m pytest tests/test_credentials.py -q
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault("DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test"))

from fastapi.testclient import TestClient  # noqa: E402
from app import config  # noqa: E402
from app.main import app  # noqa: E402

_KEYS = ["WANGP_MODE", "WANGP_COLAB_URL", "WANGP_COLAB_TOKEN",
         "ORIS_LLM_API_KEY", "ANTWAN_LLM_API_KEY", "ORIS_LLM_MODEL", "ANTWAN_LLM_MODEL",
         "ORIS_LLM_BASE_URL", "ANTWAN_LLM_BASE_URL",
         "ORIS_LLM_FALLBACK_MODEL", "ANTWAN_LLM_FALLBACK_MODEL"]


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
        r = client.post("/api/credentials", json={
            "mode": "colab",
            "colab_url": "https://example.trycloudflare.com/",
            "colab_token": "tok-secret-123",
            "llm_api_key": "sk-secret-456",
        })
        assert r.status_code == 200, r.text
        # secrets are never returned — not in save responses, not in status
        assert "tok-secret-123" not in r.text and "sk-secret-456" not in r.text
        st = r.json()
        assert st["mode"] == "colab" and st["colab_url_set"] and st["colab_token_set"] and st["llm_key_set"]
        assert st["colab_url"] == "https://example.trycloudflare.com"
        # applied live to config (no restart), standard model when only a key is given
        assert config.WANGP_MODE == "colab"
        assert config.WANGP_COLAB_TOKEN == "tok-secret-123"
        assert config.ORIS_LLM_MODEL == config.ORIS_LLM_MODEL_DEFAULT

        # empty password fields keep the saved secrets
        r2 = client.post("/api/credentials", json={
            "colab_url": "https://example.trycloudflare.com", "colab_token": "", "llm_api_key": ""})
        assert r2.json()["colab_token_set"] and r2.json()["llm_key_set"]

        # persistence: server-side file only, owner-readable
        path = Path(config.DATA_DIR) / "credentials.json"
        assert path.exists()
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o600
        assert "tok-secret-123" not in client.get("/api/credentials").text

        # clear flags remove saved secrets from storage AND live config
        r3 = client.post("/api/credentials", json={"clear_colab_token": True, "clear_llm_key": True})
        st3 = r3.json()
        assert not st3["colab_token_set"] and not st3["llm_key_set"]
        assert config.WANGP_COLAB_TOKEN == "" and config.ORIS_LLM_API_KEY == ""


def test_credentials_fallback_model_field():
    """The LLM chain's fallback model is panel-editable like the primary."""
    with TestClient(app) as client:
        r = client.post("/api/credentials", json={
            "llm_api_key": "sk-x", "llm_model": "good-primary", "llm_fallback_model": "cheap-fallback"})
        assert r.status_code == 200, r.text
        st = r.json()
        assert st["llm_model"] == "good-primary" and st["llm_fallback_model"] == "cheap-fallback"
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
    payload = {"wan_found": True, "wan_root": "/content/WanGP", "auth_required": True,
               "gpu": "NVIDIA L4", "cuda": True, "jobs": 2}

    class _Resp:
        def read(self):
            return _json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(creds.urllib.request, "urlopen", lambda req, timeout=15: _Resp())
    out = creds.test_colab_bridge()
    assert out["ok"] is True and out["wan_found"] is True
    assert out["gpu"] == "NVIDIA L4" and out["cuda"] is True and out["jobs"] == 2


def test_credentials_validation_and_colab_test_without_url():
    with TestClient(app) as client:
        assert client.post("/api/credentials", json={"mode": "nope"}).status_code == 422
        t = client.post("/api/credentials/test-colab").json()
        assert t["ok"] is False and "No Colab bridge URL" in t["error"]
