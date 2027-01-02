"""Phone-layout contracts: installable, full-screen copilot, thumb-reach actions.

Source-level checks (no browser in CI). They fail if a refactor quietly
brings back the hidden copilot rail or drops the install metadata.
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / "frontend"


def _read(rel):
    return (FRONT / rel).read_text(encoding="utf-8")


def _phone_block(css):
    # The phone pass lives in the last <=900px block after its marker comment.
    marker = css.index("phone pass (<=900px)")
    return css[marker:]


def test_app_is_installable():
    manifest = json.loads(_read("public/manifest.webmanifest"))
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/"
    assert any(i["src"].endswith("icon.svg") for i in manifest["icons"])
    html = _read("index.html")
    assert 'rel="manifest"' in html
    assert 'name="viewport"' in html and "viewport-fit=cover" in html
    assert 'name="theme-color"' in html
    assert "apple-mobile-web-app-capable" in html


def test_copilot_is_a_full_screen_sheet_on_phones():
    css = _read("src/index.css")
    # The old rule hid the copilot entirely on phones, leaving its toggle dead.
    assert not re.search(r"\.studio-copilot\s*\{\s*display:\s*none", css)
    phone = _phone_block(css)
    assert ".studio-copilot {" in phone
    assert "position: fixed" in phone and "100dvh" in phone
    assert "z-index: 1100" in phone  # sits above the tab bar (1000)


def test_thumb_reach_submit_and_tab_bar():
    css = _read("src/index.css")
    phone = _phone_block(css)
    assert ".wv-submit-bar" in phone and "position: sticky" in phone
    assert "env(safe-area-inset-bottom)" in phone
    app = _read("src/App.tsx")
    assert "aria-current={page === item.key" in app
    assert 'aria-label="Close Oris"' in app
    assert "aria-expanded={copilotOpen}" in app


def test_phone_touch_targets_and_oris_chips():
    phone = _phone_block(_read("src/index.css"))
    assert "min-height: 50px" in phone  # floating-pill tab bar targets
    assert "min-height: 40px" in phone  # topbar/chip targets
    assert ".wv-session-list" in phone and "overflow-x: auto" in phone
    assert "max-height: calc(100dvh - 340px)" in phone


def test_no_sideways_scroll_on_phones():
    css = _read("src/index.css")
    assert "overflow-x: clip" in css
    assert ".wv-msg-body" in _phone_block(css)


def test_oris_phone_strip_and_tabs_do_not_bleed_or_wrap():
    css = _read("src/index.css")
    phone = _phone_block(css)
    # AntD gutter bleed removed; the session strip is width-contained
    # and its chips drop the desktop width:100%.
    assert ".wv-section-wrap .ant-row" in phone and "margin-inline: 0" in phone
    assert "width: auto" in phone
    assert "max-width: 100%" in phone
    # Composer mode tabs never wrap labels onto two lines.
    assert ".wv-chat-composer .ant-segmented-item-label" in css
    assert "white-space: nowrap" in css
