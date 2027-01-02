"""Hosted SaaS readiness: closed registration, entrypoint secret guard,
compose/docs surface.

Registration can be closed via ANTWAN_ALLOW_REGISTRATION=0 (bootstrap
first account always allowed). The container entrypoint refuses SaaS
mode without a token-signing secret (the dev-constant fallback would
let anyone forge tokens).
"""

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.auth as auth_mod
import app.config as config
import app.db as db
from app.main import app

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _try_register(client):
    email = f"host-{uuid.uuid4().hex[:8]}@example.com"
    return client.post(
        "/api/auth/register", json={"email": email, "password": "password123"}
    )


def test_registration_closed_and_bootstrap_exception(client, monkeypatch):
    assert _try_register(client).status_code == 201  # populate the users table
    monkeypatch.setattr(config, "ALLOW_REGISTRATION", False)
    assert _try_register(client).status_code == 403
    assert auth_mod.registration_open() is False

    # Bootstrap: an empty users table always allows the first account.
    monkeypatch.setattr(db, "count_users", lambda: 0)
    assert auth_mod.registration_open() is True
    assert _try_register(client).status_code == 201


def test_health_reports_registration_open(client, monkeypatch):
    assert db.count_users() >= 0
    assert _try_register(client).status_code == 201  # populated: no bootstrap
    monkeypatch.setattr(config, "ALLOW_REGISTRATION", True)
    assert client.get("/api/health").json()["registration_open"] is True
    monkeypatch.setattr(config, "ALLOW_REGISTRATION", False)
    assert client.get("/api/health").json()["registration_open"] is False


@pytest.mark.skipif(
    shutil.which("sh") is None or os.name != "posix", reason="POSIX shell only"
)
class TestEntrypointSaasGuard:
    script = str(ROOT / "deploy" / "entrypoint.sh")

    def _run(self, env):
        base = {"PATH": "/usr/bin:/bin", "WANGP_COLAB_URL": "https://b.example"}
        return subprocess.run(
            ["sh", self.script, "echo", "started"],
            env={**base, **env},
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_refuses_saas_without_any_secret(self):
        r = self._run({"ANTWAN_REQUIRE_AUTH": "1", "WANGP_ALLOW_OPEN": "1"})
        assert r.returncode == 1
        assert "ANTWAN_AUTH_SECRET" in r.stderr
        assert "started" not in r.stdout

    def test_saas_with_secret_starts(self):
        r = self._run(
            {
                "ANTWAN_REQUIRE_AUTH": "1",
                "WANGP_ALLOW_OPEN": "1",
                "ANTWAN_AUTH_SECRET": "s" * 32,
            }
        )
        assert r.returncode == 0 and "started" in r.stdout

    def test_saas_secret_falls_back_to_api_key(self):
        r = self._run({"ANTWAN_REQUIRE_AUTH": "1", "WANGP_API_KEY": "k" * 32})
        assert r.returncode == 0

    def test_auth_off_needs_no_secret(self):
        r = self._run({"WANGP_ALLOW_OPEN": "1"})
        assert r.returncode == 0


def test_compose_and_docs_surface_saas_mode():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "ANTWAN_REQUIRE_AUTH" in compose
    assert "ANTWAN_AUTH_SECRET" in compose
    doc = (ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    assert "SaaS mode" in doc and "ANTWAN_AUTH_SECRET" in doc
    assert "ANTWAN_ALLOW_REGISTRATION" in doc
