from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_modular_frontend_structure():
    assert (ROOT / "frontend/src/api.ts").exists()
    assert (ROOT / "frontend/src/store/useAntwanCore.ts").exists()
    for view in (
        "CreateView.tsx",
        "JobsView.tsx",
        "GalleryView.tsx",
        "OrisView.tsx",
        "SetupView.tsx",
    ):
        assert (ROOT / "frontend/src/components" / view).exists()


def test_app_shell_uses_core_and_five_tabs():
    app = _read("frontend/src/App.tsx")
    assert "useAntwanCore" in app
    for tab in ("Oris", "Create", "Jobs", "Gallery", "Setup"):
        assert tab in app
    assert "studio-sidebar" in app
    assert "studio-topbar" in app
    assert "studio-console-line" in app
    assert "studio-copilot" in app
    assert "New video" in app
    assert "mobile-tabbar" in app
    assert "Colab GPU · AI" in app


def test_editorial_light_theme_present():
    main = _read("frontend/src/main.tsx")
    css = _read("frontend/src/index.css")
    assert "defaultAlgorithm" in main
    assert "#171717" in main
    assert "linear-gradient(45deg" in css  # one confined signature gradient
    assert ".wv-prompt-card" in css


def test_create_view_wan_video_style():
    create = _read("frontend/src/components/CreateView.tsx")
    # mode labels have one home (components/ui.tsx); Create imports them
    ui = _read("frontend/src/components/ui.tsx")
    assert "Text → Video" in ui and "Image → Video" in ui and "Recreate" in ui
    assert "MODE_OPTIONS" in create and 'from "./ui"' in create
    assert "Connect your GPU to start" in create
    assert "Advanced — " in create
    assert "Shape" in create and "Length" in create and "Quality" in create


def test_jobs_and_gallery_views():
    jobs = _read("frontend/src/components/JobsView.tsx")
    gallery = _read("frontend/src/components/GalleryView.tsx")
    assert "statusFilter" in jobs and "modeFilter" in jobs
    assert "Cancel" in jobs and "Retry" in jobs and "MP4" in jobs and "Delete" in jobs
    assert "Completed videos will appear here" in gallery


def test_oris_view_clean_chat():
    oris = _read("frontend/src/components/OrisView.tsx")
    assert "messages.length === 0" in oris
    assert "Read-only" in oris and '"creator"' in oris
    assert "Stop" in oris and "Send" in oris
    assert "compact" in oris
    assert "Attach latest" in oris
    assert "Export" in oris


def test_setup_view_ollama_and_status_badges():
    setup = _read("frontend/src/components/SetupView.tsx")
    assert "GPU connected" in setup
    assert "GPU not connected" in setup
    assert "Use Ollama preset (no key)" in setup
    assert "Test Colab bridge" in setup
    assert "http://127.0.0.1:11434/v1" in setup


def test_app_core_owns_state_and_streaming():
    core = _read("frontend/src/store/useAntwanCore.ts")
    assert "/messages/stream`" in core  # real route; see test_frontend_contract
    assert "AbortController" in core
    assert "submitJob" in core and "validateJob" in core
    assert "saveCredentials" in core and "testBridge" in core
    assert "gpuConnected" in core
    assert "updateApiKey" in core
    assert "switchInstance" in core
    assert "authHeaders" in core


def test_api_client_supports_instance_and_auth():
    api_js = _read("frontend/src/api.ts")
    setup = _read("frontend/src/components/SetupView.tsx")
    assert "X-Instance-Id" in api_js
    assert "X-API-Key" in api_js
    assert "Switch instance" in setup
    assert "App access key" in setup


def test_ui_status_contract_completed_is_the_worker_succeeded():
    """The queue worker writes `succeeded`; the studio UI speaks `completed`.

    Normalize once in the API client so Jobs filters, Gallery and Oris
    "Attach latest" all agree with the backend instead of silently showing
    an empty Gallery.
    """
    api_js = _read("frontend/src/api.ts")
    assert "normalizeJob" in api_js
    assert 'job.status === "succeeded" ? "completed"' in api_js
    core = _read("frontend/src/store/useAntwanCore.ts")
    assert "api.jobs(" in core
    for view in ("GalleryView.tsx", "OrisView.tsx"):
        assert "completed" in _read(f"frontend/src/components/{view}")
    jobs = _read("frontend/src/components/JobsView.tsx")
    ui = _read("frontend/src/components/ui.tsx")
    assert '"completed"' in ui and "succeeded" in ui  # kit maps the worker word
    assert "JobStatusTag" in jobs and "JOB_STATUS_OPTIONS" in jobs


def test_core_streams_live_jobs_and_alerts_on_completion():
    core = _read("frontend/src/store/useAntwanCore.ts")
    assert "/api/jobs/stream" in core
    assert "liveJobs" in core
    assert "pushBrowserNotification" in core and "ensureNotifyPermission" in core
    jobs = _read("frontend/src/components/JobsView.tsx")
    assert "job.stage" in jobs
    gallery = _read("frontend/src/components/GalleryView.tsx")
    ui = _read("frontend/src/components/ui.tsx")
    assert "Search prompts" in ui and "PromptSearchInput" in gallery
