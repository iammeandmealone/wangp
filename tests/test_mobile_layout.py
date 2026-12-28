"""Mobile-app layout: bottom tab bar + phone CSS. (No PWA — by design; the
site is a responsive web app, not an installable PWA.)

Run: python -m pytest tests/test_mobile_layout.py -q
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_mobile_tabbar_and_panel_anchors():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "mobile-tabbar" in app
    # Paged app: header nav (desktop) + bottom tab bar (mobile) switch pages
    assert "<Tabs" in app and "page-tabs" in app and 'key: "jobs"' in app and 'key: "setup"' in app
    assert "galleryItems" in app and 'key: "gallery"' in app
    # Easy Colab connect: one-tap URL copy + one-click end-to-end test job
    assert "copyColabUrl" in app and "Copy URL" in app
    assert "sendTestJob" in app and "Send tiny test job via Colab" in app
    for panel in ("create-panel", "jobs-panel", "agent-panel", "credentials-panel"):
        assert f'id="{panel}"' in app

    # Prompting-first Create form: mode-aware media slots, no generic dragger
    assert "Start image — first frame" in app and "End image — last frame" in app
    assert "Reference video — motion/camera guide" in app
    assert "Prompt — describe the video" in app  # video-only: no image prompt variant
    assert "Drop reference file(s)" not in app
    # Intuitive mode picker + pre-submit guidance
    assert "MODE_HELP" in app and "what are we making?" in app
    assert "missingMediaHint" in app
    assert "Animate image" in app and "Recreate video" in app and "Text→Image" not in app
    # Jobs: download-all zip + live timing/queue position
    assert "download-all" in app and "Download all (.zip)" in app
    assert "formatElapsed" in app and "in queue" in app
    # Jobs: status filter + search + reuse settings into Create
    assert "Reuse settings" in app and "reuseJob" in app
    assert "jobFilter" in app and "Search jobs…" in app

    # Design system: consistent cards/header/form sections (see index.css)
    assert "section-card" in app and "status-pill" in app and "brand-mark" in app
    assert "form-section-title" in app and "upload-slot" in app and "submit-btn" in app
    # WanGP core in the UI: dry-run validation + pipeline-mode switch up front
    assert "Validate in WanGP" in app and "Save pipeline mode" in app and "Ask Oris" in app
    assert "The space for the credentials" not in app  # old wall of text gone

    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "@media (max-width: 900px)" in css
    assert "safe-area-inset-bottom" in css
    assert ".mobile-tabbar" in css
    assert ".section-card" in css and ".page-wrap" in css and ".job-card" in css and ".page-tabs" in css and ".gallery-media" in css
    # Overrides must out-specify antd's generated styles (no order-dependent ties)
    assert ".app-header.ant-layout-header" in css and ".ant-segmented.mode-segmented" in css
    main = (ROOT / "frontend/src/main.jsx").read_text(encoding="utf-8")
    assert "#171717" in main and "#6366f1" not in main  # ink accent, flat light theme


def test_no_pwa_artifacts():
    # Deliberately NOT a PWA: no manifest, no icon, no service worker.
    assert not (ROOT / "frontend/public/manifest.webmanifest").exists()
    assert not (ROOT / "frontend/public/sw.js").exists()
    html = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
    assert 'rel="manifest"' not in html
    assert "apple-mobile-web-app" not in html
    main = (ROOT / "frontend/src/main.jsx").read_text(encoding="utf-8")
    assert "serviceWorker" not in main


def test_agent_profile_picker_and_loop_thoughts():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    # Oris agent profiles reachable from the chat UI, sent as context
    assert "agentProfile" in app and "agent_profile: agentProfile" in app
    assert "Media (read-only)" in app and '"creator"' in app
    # Agent-loop thoughts render above each tool step
    assert "step-thought" in app and "s.thought" in app and ".step-thought" in css


def test_agent_chat_streams_via_sse_with_fallback():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "messages/stream" in app and "getReader" in app
    assert "liveTurn" in app and "thoughtItems" in app


def test_empty_states_have_actions_and_i2v_example():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "Create your first video" in app and "Make something" in app
    assert "Clear filter &amp; search" in app
    assert "She turns and smiles at the camera" in app  # i2v motion example


def test_gallery_lightbox_and_type_filter():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "galleryShown" in app and "setLightbox" in app and "<Modal" in app
    assert "lightbox-media" in app and ".lightbox-media" in css
    assert 'label: "Videos"' in app and 'label: "Images"' in app


def test_chat_has_stop_button_wired_to_abort():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "AbortController" in app and "onCancel" in app and "streamAbortRef" in app


def test_mobile_fine_polish():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert 'className="conversations-box"' in app and ".conversations-box" in css
    assert "overflow-x: clip" in css and "-webkit-tap-highlight-color" in css
    assert "max-width: calc(100vw - 24px)" in css  # lightbox fits phones
    assert "touch-action: manipulation" in css


def test_editorial_light_theme_present():
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "#f6f6f4" in css                 # warm paper background
    assert "linear-gradient" not in css     # flat design: no gradients anywhere
    assert "background-clip: text" not in css  # solid brand wordmark, no gradient text
    assert "translateY(-3px)" in css        # lifted media cards on hover
    assert "scrollbar-width: thin" in css


def test_create_panel_seed_seconds_and_json_feedback():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert 'aria-label="Random seed"' in app
    assert "at 24fps" in app and "(live timing)" not in app
    assert "settingsJsonState" in app and "Valid JSON — merged over the fields above." in app


def test_jobs_filter_counts_cancelled_and_shot_actions():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "jobCounts" in app and 'countLabel("Cancelled", "cancelled")' in app
    assert app.count('jobAction(job, "cancel")') >= 2  # single jobs + series shots
    assert ".job-error" in css and "-webkit-line-clamp: 4" in css


def test_gallery_masonry_and_job_pipeline_strip():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "gallery-grid" in app and "gallery-tile" in app and "columns: 4 240px" in css
    assert "pipelineSteps" in app and '"Generating", "Finishing"' in app
    assert "<Steps size=" in app


def test_oris_tags_clickable_and_series_template_live():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert 'setAgentInput("What templates do you have?")' in app
    assert 'setAgentInput("Regenerate it with a new seed")' in app
    assert "Series template (from Create)" in app
    assert "form on the left" not in app


def test_setup_hints_match_state():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "Paste the bridge URL above" in app and "colab_runner.py" in app
    assert "credStatus?.colab_token_set && (" in app
    assert "credStatus?.llm_key_set && (" in app


def test_create_paste_attach_and_cmd_enter():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert '"Pasted"' in app and "into Create" in app and 'addEventListener("paste"' in app
    assert "requestSubmit" in app and "Ctrl/Cmd + Enter" in app


def test_job_cards_offer_copy_settings_json():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "copyJobSettings" in app and "Job settings copied as JSON" in app
    assert app.count("copyJobSettings(job)") >= 2  # single jobs + series shots


def test_settings_json_can_apply_to_form():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "applySettingsJson" in app and "Apply settings JSON to form" in app
    assert "applyable" in app


def test_oris_transcript_export():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "exportTranscript" in app and "oris-chat.md" in app and "Export chat" in app


def test_jobs_sort_toggle():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "jobSort" in app and "Newest first" in app and "Oldest first" in app
    assert "sortJobs" in app


def test_jobs_polling_limit_and_hidden_skip():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "/api/jobs?limit=500" in app and "!document.hidden" in app


def test_mobile_header_compact_and_steps_titles():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "header-wangp-tag" in app and ".header-wangp-tag { display: none; }" in css
    assert ".ant-steps-item-title { font-size: 11px" in css


def test_download_buttons_use_short_labels():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert app.count('pop().toUpperCase()') >= 2  # single jobs + series shots
    assert "download>{name}</Button>" not in app  # no more giant filename pills


def test_ai_only_no_procedural_demo_mode():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "Demo · CPU preview" not in app
    assert "procedural CPU preview" not in app
    assert 'value: "live"' not in app
    assert "Colab GPU · AI" in app


def test_demo_mode_points_to_colab_setup():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "Demo mode" not in app  # AI-only: no procedural demo renders
    assert "colab.research.google.com/github/iammeandmealone/wangp" in app
    assert "Open the notebook in Colab" in app


def test_create_warns_when_colab_url_missing():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "Quick start — connect your GPU" in app
    assert "Go to Setup" in app
    assert "01 · Choose what to make" in app
    assert "02 · Describe your video" in app
    assert "03 · Add media" in app
    assert "04 · Size &amp; quality" in app
    assert ".quickstart-box" in css
    assert "position: sticky;" in css


def test_create_drag_and_drop_attach():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "placeMediaFiles" in app and '"Dropped"' in app
    assert "Drop media to attach" in app and ".drop-overlay" in css
    assert 'addEventListener("drop"' in app


def test_chat_paste_and_drop_attachments():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "attachment(s) to chat" in app
    assert 'page === "agent"' in app


def test_gallery_output_can_be_reused_in_create():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "useGalleryItemInCreate" in app
    assert "Use as guide video" in app
    assert "setRefVideo(file)" in app
    assert "setRefImages((prev) => [...prev, file])" in app
    assert "setStartImage(file)" in app


def test_jobs_outputs_open_in_gallery():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert app.count("View in Gallery") >= 2
    assert "function openInGallery(job, name)" in app
    assert 'setPage("gallery")' in app


def test_create_draft_autosaves_locally():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "antwan.createDraft.v1" in app
    assert "localStorage.getItem(CREATE_DRAFT_KEY)" in app
    assert "localStorage.setItem(CREATE_DRAFT_KEY" in app
    assert "attached files are not saved" in app
    assert "Clear draft" in app


def test_job_details_drawer():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "Drawer" in app
    assert app.count("icon={<EyeOutlined />}") == 2
    assert "Copy ID" in app
    assert "job details" in app
    assert "Settings JSON" in app
    assert "const detailJob" in app


def test_gallery_selected_zip_ui():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "/api/gallery/download-selected" in app
    assert "ZIP selected" in app
    assert "Select for ZIP" in app
    assert "Select shown" in app


def test_shortcut_help_and_tab_keys():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "Shortcuts & gestures" in app
    assert "Keyboard shortcuts (?)" in app
    assert '"1": "create"' in app
    assert '"5": "setup"' in app
    assert "isContentEditable" in app


def test_job_drawer_outputs_can_be_reused_in_create():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "setJobDetail(null); useGalleryItemInCreate(j, name)" in app
    assert '"Use as guide"' in app


def test_setup_ollama_preset():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "Use Ollama preset (local, no key)" in app
    assert "127.0.0.1:11434/v1" in app
    assert "ollama pull llama3.1" in app


def test_colab_notebook_runs_ollama_too():
    import json as _json
    nb = _json.loads((ROOT / "colab/WanGP_Colab.ipynb").read_text(encoding="utf-8"))
    sources = ["".join(c.get("source", [])) for c in nb["cells"] if c.get("cell_type") == "code"]
    ollama_cells = [s for s in sources if '"ollama", "pull"' in s]
    assert ollama_cells, "notebook has no Ollama cell"
    compile(ollama_cells[0], "<notebook-ollama-cell>", "exec")  # valid Python
    joined = "\n".join(sources)
    assert "OLLAMA_TUNNEL_URL" in joined and "11434" in joined
    assert "LLM base URL (Ollama, optional)" in joined


def test_jobs_mode_filter():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "jobModeFilter" in app
    assert "All modes" in app
    assert "Filter by mode" in app
    assert "j.mode !== jobModeFilter" in app


def test_job_settings_downloadable_file():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "function downloadJobSettings(job)" in app
    assert "Download settings JSON" in app
    assert "antwan-job-" in app and "-settings.json" in app
    assert app.count("jobSettingsPayload(job)") >= 2  # copy + download share one payload


def test_oris_attach_latest_output_button():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "attachLatestOutputToChat" in app
    assert "Attach latest output" in app
    assert "from your latest job" in app


def test_console_structure_present():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "console-strip" in app and "~/antwan$" in app
    assert ".console-strip" in css and ".console-cursor" in css
    assert "ui-monospace" in css


def test_alignment_rhythm_present():
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "alignment pass" in css
    assert ".app-header .ant-btn { height: 40px; }" in css
    assert 'size="small" value={jobModeFilter}' not in app  # toolbar controls share one height


def test_layout_pass_present():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "create-side" in app and ".create-side" in css
    assert "xl={12}" in app  # single jobs in a 2-column grid on wide screens
    assert "max-width: 1180px" in css  # Setup column widened


def test_command_palette_present():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/index.css").read_text(encoding="utf-8")
    assert "Command palette" in app
    assert '(e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k"' in app
    assert "paletteCommands" in app and "Attach latest output to chat" in app
    assert ".agent-side" in css and "position: sticky" in css


def test_command_palette_keyboard_navigation():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "paletteIndex" in app and "paletteActive" in app
    assert '"ArrowDown"' in app and '"ArrowUp"' in app
    assert "navigate · Enter run" in app


def test_palette_actions_and_keywords():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "Refresh jobs list" in app
    assert "Validate current form in WanGP" in app
    assert "Open Colab notebook" in app
    assert "c.keywords" in app and "end to end e2e" in app
