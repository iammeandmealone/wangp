"""Mobile-app layout: bottom tab bar + phone CSS. (No PWA — by design; the
site is a responsive web app, not an installable PWA.)

Run: python -m pytest tests/test_mobile_layout.py -q
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_mobile_tabbar_and_panel_anchors():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "mobile-tabbar" in app
    # Easy Colab connect: one-tap URL copy + one-click end-to-end test job
    assert "copyColabUrl" in app and "Copy URL" in app
    assert "sendTestJob" in app and "Send tiny test job via Colab" in app
    for panel in ("create-panel", "jobs-panel", "agent-panel", "credentials-panel"):
        assert f'id="{panel}"' in app

    # Prompting-first Create form: mode-aware media slots, no generic dragger
    assert "Start image — first frame" in app and "End image — last frame" in app
    assert "Reference video — motion/camera guide" in app
    assert "Image prompt — describe the picture" in app
    assert "Drop reference file(s)" not in app
    # Intuitive mode picker + pre-submit guidance
    assert "MODE_HELP" in app and "what are we making?" in app
    assert "missingMediaHint" in app
    assert "Animate image" in app and "Recreate video" in app and "Create image" in app
    # Jobs: download-all zip + live timing/queue position
    assert "download-all" in app and "Download all (.zip)" in app
    assert "formatElapsed" in app and "in queue" in app

    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "@media (max-width: 900px)" in css
    assert "safe-area-inset-bottom" in css
    assert ".mobile-tabbar" in css


def test_no_pwa_artifacts():
    # Deliberately NOT a PWA: no manifest, no icon, no service worker.
    assert not (ROOT / "frontend/public/manifest.webmanifest").exists()
    assert not (ROOT / "frontend/public/sw.js").exists()
    html = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
    assert 'rel="manifest"' not in html
    assert "apple-mobile-web-app" not in html
    main = (ROOT / "frontend/src/main.jsx").read_text(encoding="utf-8")
    assert "serviceWorker" not in main
