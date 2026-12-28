"""Mobile-app shell: PWA manifest/meta/service worker + bottom tab bar wiring.

Run: python -m pytest tests/test_pwa.py -q
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_pwa_manifest_icon_and_service_worker():
    manifest = json.loads((ROOT / "frontend/public/manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["short_name"] == "Antwan"
    assert manifest["display"] == "standalone"
    assert manifest["theme_color"] == "#0d1117"

    html = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
    assert 'rel="manifest"' in html
    assert "theme-color" in html
    assert "viewport-fit=cover" in html  # notch/home-indicator safe areas

    assert (ROOT / "frontend/public/icon.svg").exists()
    assert (ROOT / "frontend/public/sw.js").exists()
    # service worker is registered for production builds only (never stale dev)
    main = (ROOT / "frontend/src/main.jsx").read_text(encoding="utf-8")
    assert "serviceWorker" in main and "import.meta.env.PROD" in main


def test_mobile_tabbar_and_panel_anchors():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "mobile-tabbar" in app
    for panel in ("create-panel", "jobs-panel", "agent-panel", "credentials-panel"):
        assert f'id="{panel}"' in app

    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "@media (max-width: 900px)" in css
    assert "safe-area-inset-bottom" in css
    assert ".mobile-tabbar" in css
