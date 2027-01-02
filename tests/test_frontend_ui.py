"""Source-level checks for the shared frontend UI kit (components/ui.tsx).

The studio views (Jobs / Gallery / Create) must all draw their mode/status
vocabulary, copy-to-clipboard behavior, and empty states from the one kit
instead of re-declaring (and subtly diverging) copies.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "frontend" / "src"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_ui_kit_exports_the_shared_vocabulary():
    ui = _read("components/ui.tsx")
    for name in (
        "MODE_OPTIONS",
        "MODE_FILTER_OPTIONS",
        "MODE_LABELS",
        "modeLabel",
        "VIDEO_FILE_RE",
        "JOB_STATUS_OPTIONS",
        "JobStatusTag",
        "CopyButton",
        "EmptyState",
    ):
        assert "export" in ui and name in ui, name
    # status pills cover every UI status, with the worker's raw word mapped
    for status in (
        "queued",
        "running",
        "completed",
        "failed",
        "cancelled",
        "succeeded",
    ):
        assert status in ui, status


def test_copy_button_surfaces_clipboard_failures():
    ui = _read("components/ui.tsx")
    assert "navigator.clipboard" in ui
    assert "message.error" in ui  # denied/unavailable clipboard is not silent
    # views must not hand-roll clipboard writes anymore (only the kit does)
    for view in ("components/JobsView.tsx", "components/GalleryView.tsx"):
        assert "navigator.clipboard" not in _read(view), view


def test_views_consume_the_kit():
    jobs = _read("components/JobsView.tsx")
    gallery = _read("components/GalleryView.tsx")
    create = _read("components/CreateView.tsx")
    for src in (jobs, gallery, create):
        assert 'from "./ui"' in src
    assert "JobStatusTag" in jobs and "STATUS_COLOR" not in jobs
    assert (
        "ModeFilterSelect" in jobs and "ModeFilterSelect" in gallery
    )  # mode filter lives in the kit
    assert "MODE_OPTIONS" in create and 'from "./ui"' in create
    # job actions are busy-guarded against double-fire
    assert "busyAction" in jobs and "loading=" in jobs
    # shared served-file URL builder from the API client
    api_ts = _read("api.ts")
    assert "jobOutputUrl" in api_ts
    assert "api.jobOutputUrl" in jobs and "api.jobOutputUrl" in gallery


def test_gallery_toolbar_cannot_be_trapped_by_an_empty_search():
    gallery = _read("components/GalleryView.tsx")
    # the old early return unmounted the toolbar when a search matched
    # nothing under "All modes"; the empty state must offer a way back out
    assert 'items.length === 0 && modeFilter === "all"' not in gallery
    assert "Clear search" in gallery
    assert "hasCompleted" in gallery  # "none yet" vs "no matches"
    assert "EmptyState" in gallery


def test_nodes_delete_flow_is_confirmed_and_busy_guarded():
    nodes = _read("components/NodesView.tsx")
    # permanent delete must ask first (Jobs/Memories already did) ...
    assert "Popconfirm" in nodes and "Delete this flow?" in nodes
    # ... and cannot double-fire while the delete is in flight
    assert "deleting" in nodes and "loading={deleting}" in nodes
    assert "Flow deleted" in nodes
    # a run can never be double-started (Retry button included)
    assert "if (busy || running) return;" in nodes
    assert "loading={running || busy}" in nodes


def test_nodes_block_drawer_distinguishes_loading_error_and_empty():
    nodes = _read("components/NodesView.tsx")
    assert "kindsState" in nodes and "loadKinds" in nodes
    assert (
        "SkeletonCards" in nodes and "Couldn't load blocks" in nodes
    )  # loading != error != empty
    assert "Blocks are loading" not in nodes  # the old forever-loading text
    assert "EmptyState" in nodes
    # flow switching / renaming freezes while a run is in flight
    assert nodes.count("disabled={running}") >= 3


def test_setup_uses_kit_copy_and_guards_its_buttons():
    setup = _read("components/SetupView.tsx")
    ui = _read("components/ui.tsx")
    assert "iconOnly" in ui  # kit supports the Input-addon copy button
    assert "CopyButton" in setup and 'from "./ui"' in setup
    assert "navigator.clipboard" not in setup  # only the kit touches it
    assert "disabled={saving}" in setup
    assert "disabled={testing}" in setup
    assert "disabled={llmTesting}" in setup


def test_create_submit_and_validate_cannot_double_fire():
    create = _read("components/CreateView.tsx")
    # re-entry guards at the handler level (double-click / Ctrl+Enter),
    # not just the buttons' loading spinners
    assert "if (!submitting)" in create
    assert "if (!validating && !submitting)" in create
    assert "disabled={submitting}" in create
    assert "disabled={validating || submitting}" in create
    # unlabeled controls get accessible names (placeholders alone don't)
    assert 'aria-label="Video prompt"' in create
    assert 'aria-label="Antwan preset or template"' in create
    for group in ("Shape", "Length", "Quality"):
        assert f'aria-label="{group}"' in create, group


def test_prompt_library_save_is_pure_with_duplicate_feedback():
    store = _read("store/usePromptLibrary.ts")
    # no side-effect flag set inside the state updater anymore
    assert "added = true" not in store
    # saving the same prompt twice says so instead of silently doing nothing
    assert "Already in your saved prompts" in store
    assert "promptsRef" in store


def test_jobs_and_gallery_share_toolbar_controls():
    ui = _read("components/ui.tsx")
    jobs = _read("components/JobsView.tsx")
    gallery = _read("components/GalleryView.tsx")
    assert "ModeFilterSelect" in ui and "PromptSearchInput" in ui
    for src in (jobs, gallery):
        assert "<ModeFilterSelect" in src and "<PromptSearchInput" in src
        # the hand-rolled toolbar search/mode markup lives only in the kit now
        assert 'placeholder="Search prompts…"' not in src
    assert ui.count('placeholder="Search prompts…"') == 1


def test_app_shell_navigation_and_shortcut_guards():
    app = _read("App.tsx")
    # both navs mark the current page (mobile tabbar already did)
    assert app.count('aria-current={page === item.key ? "page" : undefined}') == 2
    # copilot toggle is associated with its panel
    assert 'aria-controls="oris-copilot-panel"' in app
    assert 'id="oris-copilot-panel"' in app
    # the auth redirect sees the current pathname (no stale closure) ...
    assert "[message, navigate, pathname]" in app
    # ... and digit shortcuts don't navigate behind the open shortcuts sheet
    assert "if (shortcutsOpen) return;" in app


def test_oris_session_actions_are_confirmed_and_busy_guarded():
    oris = _read("components/OrisView.tsx")
    assert "Delete this chat?" in oris and "Popconfirm" in oris
    assert "sessionBusy" in oris and 'runSessionAction("delete"' in oris
    assert 'runSessionAction("new"' in oris
    # async parent handlers are typed as such (App passes core's async fns)
    assert "void | Promise<void>" in oris


def test_core_store_writes_are_single_flight():
    core = _read("store/useAntwanCore.ts")
    assert "inFlightRef" in core and "const guard" in core and "const release" in core
    # every async write goes through the guard (count includes job actions,
    # keyed per job+kind so different jobs still act in parallel)
    for key in (
        'guard("createJob")',
        'guard("validate")',
        'guard("saveCred")',
        'guard("bridge")',
        'guard("llm")',
        'guard("newSession")',
        'guard("deleteSession")',
        'guard("chat")',
        "job:${kind}:${id}",
    ):
        assert key in core, key
    assert core.count("release(") >= 9
    # switching instance aborts an in-flight chat stream (no orphan writes)
    switch = core.split("const switchInstance")[1].split("}, [message]);")[0]
    assert "streamAbortRef.current?.abort()" in switch
    # SSE feed + completion alerts survive (existing contract, keep honest)
    assert "/api/jobs/stream" in core and "pushBrowserNotification" in core


def test_error_boundary_shows_readable_detail():
    boundary = _read("components/ErrorBoundary.tsx")
    assert "instanceof Error" in boundary
    assert "Something unexpected happened" in boundary
    # the old cast could render "[object Object]" for plain-object throws
    assert "as { message?: string }" not in boundary


def test_nodes_schedule_controls_wired():
    nodes_view = _read("components/NodesView.tsx")
    api_ts = _read("api.ts")
    types = _read("types.ts")
    repo = ROOT.parent.parent
    nodes_py = (repo / "backend/app/nodes.py").read_text(encoding="utf-8")
    # backend: cron engine + scheduler tick exist and are lifespan-started
    assert "def parse_cron" in nodes_py and "def tick_schedules" in nodes_py
    assert "start_scheduler" in (repo / "backend/app/main.py").read_text(
        encoding="utf-8"
    )
    # frontend: presets + custom cron + enable switch + next-run display
    assert "SCHEDULE_PRESETS" in nodes_view and "scheduleCron" in nodes_view
    assert 'aria-label="Flow schedule"' in nodes_view
    assert 'aria-label="Enable schedule"' in nodes_view
    assert "next_run_at" in nodes_view and "schedule_cron" in api_ts
    assert "next_run_at" in types and "schedule_enabled" in types


def test_nodes_custom_cron_preset_is_reachable():
    nodes = _read("components/NodesView.tsx")
    # Selecting "Custom cron…" used to be swallowed (cron unchanged), so the
    # derived preset never became "__custom__" and the input never showed.
    assert "scheduleCustom" in nodes
    assert "setScheduleCustom(true)" in nodes
    assert "schedulePreset = scheduleCustom" in nodes
    # a loaded non-preset cron re-enters custom mode; clearing it disables
    assert "setScheduleCustom(Boolean(cron)" in nodes
    assert "if (!v.trim()) setScheduleEnabled(false)" in nodes
    assert 'if (v !== "__custom__") setScheduleCron(v)' not in nodes


def test_nodes_validation_and_polling_cannot_go_stale():
    nodes = _read("components/NodesView.tsx")
    # async replies are sequenced + mounted-guarded, so a slow earlier
    # response can never overwrite a newer verdict/graph
    assert "checkSeqRef" in nodes and "graphSeqRef" in nodes and "mountedRef" in nodes
    # editing the stack invalidates the old verdict immediately (Run was
    # trusted a verdict computed for blocks that no longer exist)
    assert "setVerdict({ ok: false, errors: [] })" in nodes
    # a failed check says so instead of leaving the last verdict in place
    assert "Couldn't validate this flow" in nodes
    # polling: stable interval, one request at a time, terminal toast once
    assert "pollInFlightRef" in nodes and "runToastRef" in nodes
    assert "[runId, runStatus, message]" in nodes
    assert "runId = run?.id" in nodes
    assert "activeRunIdRef" in nodes and "graphSeqAtSave" in nodes


def test_nodes_stack_edits_are_functional_and_loaded_blocks_normalized():
    nodes = _read("components/NodesView.tsx")
    # edits apply to the latest stack, not a render-closure snapshot
    assert "setStack" not in nodes
    assert "setBlocks((prev) => prev.map" in nodes
    assert "setBlocks((prev) => prev.filter" in nodes
    # loaded graphs get unique ids + a params object before they render
    assert "normalizeLoadedBlocks(g.blocks)" in nodes
    assert "seen.has(givenId)" in nodes
    # a drag-hold pending at unmount never fires afterwards
    assert "useEffect(() => cancelHold, [])" in nodes
    # malformed param values coerce instead of tripping the controls
    assert "String(value)" in nodes and "Number.isFinite(value)" in nodes
    # save is single-flight at the ref level and refuses a blank name
    assert "busyRef" in nodes and "Give this flow a name first" in nodes


def test_app_reuse_prefill_is_monotonic_and_one_shot():
    app = _read("App.tsx")
    create = _read("components/CreateView.tsx")
    # clock-based nonces could collide; a sequence cannot
    assert "reuseSeqRef" in app
    assert "Date.now()" not in app
    # one queueReuse helper serves Oris page, Jobs reuse, and the copilot
    assert app.count("queueReuse") >= 4
    assert "onReuseConsumed={clearReuseJob}" in app
    assert "setReuseJob(null)" in app
    # Create consumes the prefill once, then App drops it for good
    assert "onReuseConsumed?.()" in create
    assert "[reuseJob, onReuseConsumed]" in create


def test_oris_composer_draft_lives_in_store_per_session():
    oris = _read("components/OrisView.tsx")
    core = _read("store/useAntwanCore.ts")
    app = _read("App.tsx")
    # the view unmounts on navigation / copilot toggles, so it must not own
    # the draft any more — text typed there used to vanish silently
    assert "const [input, setInput]" not in oris
    assert "const [profile, setProfile]" not in oris
    assert "const [files, setFiles]" not in oris
    assert "onClearDraft()" in oris
    # the store keeps one draft per session, plus a pending bucket claimed
    # when the first/new session materializes
    assert "Record<string, ComposerDraft>" in core
    assert "claimPendingDraft" in core
    # send clears text+attachments but keeps the chosen profile
    assert 'input: "", files: []' in core
    # attachments are deduped and capped at the store boundary, mirroring
    # the backend's per-message cap (picker, paste, attach-latest alike)
    assert "MAX_DRAFT_FILES = 10" in core and "MAX_AGENT_UPLOAD_FILES" in core
    assert "lastModified" in core
    # deleted sessions / switched scopes drop their buckets (no stale drafts)
    assert "delete next[sessionId]" in core
    assert "setDrafts({})" in core
    # both Oris mounts (full page + copilot) drive the same controlled draft
    assert app.count("input={core.draftInput}") == 2
    assert app.count("onClearDraft={core.clearDraft}") == 2


def test_oris_chat_view_follows_stream_and_uses_authed_attach():
    oris = _read("components/OrisView.tsx")
    core = _read("store/useAntwanCore.ts")
    # the chat box scrolls internally; streaming replies must follow it,
    # without yanking the scroll from someone reading older messages
    assert "chatBoxRef" in oris and "stickToBottomRef" in oris
    assert "el.scrollTop = el.scrollHeight" in oris
    assert "onScroll={onChatScroll}" in oris
    # attach-latest goes through the shared client: encoded ids and the
    # access-key header (bare fetch 401s whenever a key is configured)
    assert "api.jobOutputUrl(latest.id, base)" in oris
    assert "authHeaders()" in oris
    assert "await fetch(url);" not in oris
    # transcript export: anchor mounted for the click, blob revoked late
    # enough not to cancel the download it just started
    assert "document.body.appendChild(a)" in oris
    assert "window.setTimeout(() => URL.revokeObjectURL(url), 1000)" in oris
    # session list distinguishes still-loading from really-empty
    assert "sessionsLoading" in oris and "Loading chats" in oris
    assert "sessionsLoading: sessionsQ.isPending" in core


def test_setup_credentials_fields_match_backend_surface():
    setup = _read("components/SetupView.tsx")
    types = _read("types.ts")
    # the fallback model was saved/applied backend-side but unreachable in UI
    assert "llmFallbackModel" in setup
    assert "llm_fallback_model: llmFallbackModel.trim()" in setup
    assert "llm_key_set" in types and "llm_fallback_model" in types
    # saved secrets can actually be removed from the panel (backend flags
    # existed long before the buttons did), behind a confirm
    assert "clear_colab_token" in setup and "clear_llm_key" in setup
    assert "Remove saved token" in setup and "Popconfirm" in setup


def test_setup_tests_save_first_and_results_go_stale():
    setup = _read("components/SetupView.tsx")
    core = _read("store/useAntwanCore.ts")
    # Test buttons probe the saved server config: they save the form first
    # (and don't probe at all when the save fails), instead of verdicting
    # stale values while looking current
    assert setup.count("await handleSave()") == 2
    assert "bridgeStale" in setup and "llmStale" in setup
    # secrets leave the form once saved server-side
    assert 'setColabToken("")' in setup and 'setLlmKey("")' in setup
    # the store reports save success/failure so chaining can gate on it
    seg = core.split("const saveCredentials")[1].split("const testBridge")[0]
    assert "return true;" in seg and "return false;" in seg
    # the form seeds once per mount, every field: a server-cleared value
    # really clears, and refetches can't clobber in-progress edits
    assert "seededRef" in setup
    assert 'setColabUrl(credStatus.colab_url || "")' in setup
    assert "if (credStatus.colab_url) setColabUrl" not in setup


def test_jobs_gallery_filters_persist_for_the_session():
    ui = _read("components/ui.tsx")
    jobs = _read("components/JobsView.tsx")
    gallery = _read("components/GalleryView.tsx")
    # the kit hook: session storage, default clears the key, storage
    # failures (private mode) fall back to plain state
    assert "export function useSessionState" in ui
    assert "sessionStorage.setItem(key, v)" in ui
    assert 'useSessionState("wangp:jobs:status"' in jobs
    assert 'useSessionState("wangp:gallery:mode"' in gallery
    # Jobs' no-match empty state offers the way back out, like Gallery's
    assert "Clear filters" in jobs


def test_jobs_actions_tracked_in_parallel_and_progress_clamped():
    jobs = _read("components/JobsView.tsx")
    # a set of in-flight actions (ref-guarded), not one slot that a second
    # job's action could overwrite mid-flight
    assert "busyActions" in jobs and "busyRef" in jobs
    assert "setBusyAction(" not in jobs
    assert "busyActions.has(" in jobs
    # progress from the wire can't push the bar past 100% (or below 0)
    assert "Math.min(100, Math.max(0," in jobs


def test_gallery_preview_resolves_the_live_item():
    gallery = _read("components/GalleryView.tsx")
    # preview follows the item key against the live list, so a vanished
    # job/output closes the modal instead of playing a dead URL
    assert "previewKey" in gallery
    assert "items.find((i) => i.key === previewKey)" in gallery
    assert "setPreviewItem" not in gallery


def test_jobs_gallery_videos_load_lazily_near_viewport():
    ui = _read("components/ui.tsx")
    jobs = _read("components/JobsView.tsx")
    gallery = _read("components/GalleryView.tsx")
    # one shared lazy component: source only attaches near the viewport,
    # with a plain-video fallback where IntersectionObserver is unavailable
    assert "export function LazyVideo" in ui
    assert "IntersectionObserver" in ui and "rootMargin" in ui
    assert "<LazyVideo src={firstVideo.url}" in jobs
    assert "<LazyVideo src={item.url}" in gallery
    # the preview modal is an explicit open: it stays eager/autoplay
    assert gallery.count("<LazyVideo") == 1
    assert "autoPlay" in gallery


def test_create_form_posts_field_names_the_backend_reads():
    create = _read("components/CreateView.tsx")
    api_ts = _read("api.ts")
    # both job endpoints read form field "settings"; "settings_json" was
    # silently ignored, making the whole custom-settings box a no-op
    assert 'fd.append("settings", settingsText)' in create
    assert 'fd.append("settings_json"' not in create
    # the API-key form field never existed backend-side (header auth only,
    # entered in Setup): the dead field is gone
    assert 'fd.append("api_key"' not in create
    assert 'label="API key (optional)"' not in create
    # only the current mode's media slots are submitted
    assert 'mode === "image_to_video" && endImage' in create
    assert 'mode === "video_recreate" && refVideo' in create
    # settings JSON is validated in the browser before any round-trip
    assert "settingsParseError" in create
    assert 'validateStatus={settingsParseError ? "error" : undefined}' in create
    # prompt bounds mirror the backend's 8000-char validation
    assert create.count("maxLength={8000}") == 2
    # model suggestions follow the current mode
    assert ".filter((m) => !m.mode || m.mode === mode)" in create
    # job action ids encoded like every other id in the client
    assert "encodeURIComponent(id)" in api_ts


def test_error_boundary_resets_on_navigation():
    boundary = _read("components/ErrorBoundary.tsx")
    main = _read("main.tsx")
    # navigating (incl. the back button) clears a caught error instead of
    # stranding the studio on the fallback screen until a full reload
    assert "locationKey" in boundary and "componentDidUpdate" in boundary
    assert "useLocation" in main and "locationKey={pathname}" in main


def test_prompt_library_normalizes_loads_and_syncs_between_tabs():
    store = _read("store/usePromptLibrary.ts")
    # stored entries are normalized on load: unique ids/texts, capped
    assert "seenText" in store and "seenIds" in store
    # actions commit through the ref synchronously (no stale-list decisions
    # for back-to-back clicks in one tick)
    assert "promptsRef.current = next" in store
    # another tab's writes are adopted instead of clobbered
    assert 'addEventListener("storage"' in store


def test_e2e_smoke_covers_view_state_persistence():
    smoke = (ROOT.parent.parent / "e2e/smoke.mjs").read_text(encoding="utf-8")
    assert "Oris draft survives navigation" in smoke
    assert "Jobs search survives navigation" in smoke


def test_e2e_smoke_covers_invalid_settings_block():
    smoke = (ROOT.parent.parent / "e2e/smoke.mjs").read_text(encoding="utf-8")
    # the Create form's browser-side JSON validation must stay covered: type
    # broken JSON, expect the inline field error, and expect no job created
    assert "invalid settings JSON blocks submit" in smoke
    assert "ant-form-item-has-error" in smoke
    assert "custom settings" in smoke.lower()


def test_store_invalidates_session_when_chat_aborts_or_errors():
    src = (ROOT / "store" / "useAntwanCore.ts").read_text(encoding="utf-8")
    # the success path invalidates the session query once; the catch path
    # (Stop button abort, network drop) must invalidate too, or the
    # optimistic bubbles — including an empty assistant reply — stick around
    assert src.count('queryKey: ["session", chat]') >= 2
    # completion-alert bookkeeping resets on BOTH scope switches, so a key
    # change can't re-alert transitions from the previous scope's snapshot
    assert src.count("knownStatusRef.current = {}") >= 2


def test_studio_theme_dark_mode_wiring():
    """Light/dark is one system: the provider persists the choice and
    mirrors it to <html data-theme>, AntD tokens follow the mode, the
    CSS-variable layer switches with the same attribute, and the topbar
    toggle is reachable. Both palettes mirror each other (CSS vars in
    index.css <-> studioTokens in main.tsx)."""
    main = _read("main.tsx")
    theme = _read("theme.tsx")
    app = _read("App.tsx")
    css = _read("index.css")
    # AntD follows the mode; both token palettes live in main.tsx
    assert "darkAlgorithm" in main and "defaultAlgorithm" in main
    assert "studioTokens" in main and "<ThemedRoot" in main
    assert "<ThemeProvider>" in main
    # provider: persisted (antwan-theme), OS-defaulted, mirrored to <html>
    assert "antwan-theme" in theme and "prefers-color-scheme" in theme
    assert "dataset.theme" in theme and "localStorage" in theme
    assert "export function ThemeToggle" in theme
    # toggle reachable from the App topbar
    assert "<ThemeToggle" in app
    # CSS layer: variables for both palettes, switched by the attribute
    assert '[data-theme="dark"]' in css and "--text-primary:" in css
    assert "var(--surface)" in css and "var(--fill-primary)" in css
    # the accent system: vivid rose tokens + sharp semantic colors behind
    # the one signature gradient (brand mark, actions, active pill)
    assert "#ff2e63" in main and "#ff6b8a" in main
    assert "colorSuccess" in main and "#00b578" in main
    assert "--shadow-card:" in css and "var(--shadow-card)" in css
    assert (
        ".wv-prompt-card::before" in css and "var(--shadow-lift)" in css
    )  # card system
    assert ".wv-setup-wrap .ant-card" in css and ".studio-copilot::before" in css
    assert "--accent-gradient:" in css and "var(--accent-gradient)" in css
    assert "linear-gradient(45deg" in css  # the single signature gradient
    assert ".ant-modal-content" in css and "background-clip: text" in css
    assert (
        ".empty-illo" in css
        and "MotionConfig" in main
        and 'reducedMotion="user"' in main
    )
    assert ".wv-advanced.ant-collapse" in css  # Create flagship surfaces
    assert ".skeleton-card" in css and "progress-sheen" in css  # loading + progress
    assert "color-mix" in css and ".nodes-dock" in css  # workshop surfaces
    assert ".wv-toolbar .ant-select .ant-select-selector" in css  # toolbar surfaces
    assert ".wv-chat-box .wv-msg-body" in css  # borderless bubbles in panel
    assert (
        "1px solid var(--border-soft)" in css and ".nodes-dock" in css
    )  # fair hairlines
    assert ".wv-session-list .empty-illo" in css  # Oris layout
    assert ".wv-setup-wrap .ant-input" in css  # form wells


def test_saas_login_gate():
    # Opt-in SaaS gate: token plumbing in the API client, the gate component,
    # and App's health-driven switch (all inert when auth is off).
    api_src = _read("api.ts")
    assert "antwan.token" in api_src
    assert "Authorization" in api_src and "Bearer" in api_src
    assert "/api/auth/login" in api_src and "/api/auth/register" in api_src

    login = _read("components/LoginView.tsx")
    assert "Sign in" in login and "Create account" in login
    assert "login-card" in login

    app_src = _read("App.tsx")
    assert "user_auth_required" in app_src
    assert "LoginView" in app_src and "Sign out" in app_src

    css = _read("index.css")
    assert ".login-card" in css and ".studio-user-signout" in css


def test_saas_billing_card():
    # Billing UI: API methods, the health-gated card, and its Setup mount.
    api_src = _read("api.ts")
    assert "/api/billing/subscription" in api_src
    assert "/api/billing/subscribe" in api_src
    assert "cancelBilling" in api_src

    card = _read("components/BillingCard.tsx")
    assert "user_auth_required" in card  # hidden on single-tenant installs
    assert "Upgrade to Pro" in card and "Cancel Pro" in card
    assert "billing-usage-fill" in card

    setup = _read("components/SetupView.tsx")
    assert "BillingCard" in setup

    css = _read("index.css")
    assert ".billing-usage-track" in css


def test_saas_admin_panel_and_history():
    # Admin panel + usage-history bars: API methods, components, Setup mount.
    api_src = _read("api.ts")
    assert "/api/admin/users" in api_src and "/api/admin/overview" in api_src
    assert "usage-history" in api_src

    admin = _read("components/AdminView.tsx")
    assert "Instance admin" in admin and "Grant Pro" in admin
    assert "authHeaders" in admin  # silent probe: invisible to non-admins

    card = _read("components/BillingCard.tsx")
    assert "billing-history-bar" in card and "usageHistory" in card

    setup = _read("components/SetupView.tsx")
    assert "AdminView" in setup

    css = _read("index.css")
    assert ".admin-stat" in css and ".billing-history-bars" in css


def test_saas_password_reset_ui():
    # Forgot mode on the login gate + the standalone reset landing page.
    api_src = _read("api.ts")
    assert "/api/auth/forgot-password" in api_src
    assert "/api/auth/reset-password" in api_src

    login = _read("components/LoginView.tsx")
    assert "Forgot password?" in login and "Email me a reset link" in login

    reset = _read("components/ResetPasswordView.tsx")
    assert "Set a new password" in reset and "resetPassword" in reset

    app_src = _read("App.tsx")
    assert "/reset-password" in app_src and "ResetPasswordView" in app_src

    css = _read("index.css")
    assert ".login-forgot-link" in css and ".login-success" in css


def test_saas_email_verification_ui():
    # Verify landing page + resend mode on the login gate + App routing.
    api_src = _read("api.ts")
    assert "/api/auth/verify-email" in api_src
    assert "/api/auth/resend-verification" in api_src

    verify = _read("components/VerifyEmailView.tsx")
    assert "Verify your email" in verify and "verifyEmail" in verify

    login = _read("components/LoginView.tsx")
    assert "Resend verification email" in login

    app_src = _read("App.tsx")
    assert "/verify-email" in app_src and "VerifyEmailView" in app_src


def test_saas_account_card():
    # Account self-management card: API methods, component, Setup mount.
    api_src = _read("api.ts")
    assert "/api/auth/change-password" in api_src
    assert "/api/auth/change-email" in api_src

    card = _read("components/AccountCard.tsx")
    assert "Change password" in card and "Change email" in card
    assert "user_auth_required" in card  # hidden on single-tenant installs
    assert "setToken" in card  # adopts the fresh token after password change

    setup = _read("components/SetupView.tsx")
    assert "AccountCard" in setup


def test_saas_audit_feed_ui():
    # Audit feed: API method, AdminView section, row styling.
    api_src = _read("api.ts")
    assert "/api/admin/audit" in api_src and "adminAudit" in api_src

    admin = _read("components/AdminView.tsx")
    assert "Recent activity" in admin and "admin-audit-row" in admin

    css = _read("index.css")
    assert ".admin-audit-row" in css


def test_saas_registration_gate_ui():
    # Login gate hides the Create-account tab when registration is closed.
    login = _read("components/LoginView.tsx")
    assert "registration_open" in login and "regOpen" in login


def test_saas_showcase_and_pricing_ui():
    # Public surfaces: showcase wall/page, pricing page, gallery share.
    api_src = _read("api.ts")
    assert "/api/public/jobs" in api_src and "setJobShare" in api_src
    assert "publicJobUrl" in api_src

    wall = _read("components/ShowcaseWall.tsx")
    assert "Made with Antwan" in wall
    page = _read("components/ShowcaseView.tsx")
    assert "isn&apos;t public" in page or "isn't public" in page
    pricing = _read("components/PricingView.tsx")
    assert "plan-card" in pricing and "featured" in pricing

    gallery = _read("components/GalleryView.tsx")
    assert "ShareAltOutlined" in gallery and "setJobShare" in gallery

    app_src = _read("App.tsx")
    assert 'pathname === "/pricing"' in app_src
    assert 'pathname === "/showcase"' in app_src
    assert 'pathname.startsWith("/s/")' in app_src

    login = _read("components/LoginView.tsx")
    assert "Browse the showcase" in login

    css = _read("index.css")
    assert ".showcase-wall-grid" in css and ".plan-card.featured" in css


def test_offering_page_ui():
    # Public offering page presents Antwan's offering; the models are
    # other makers' and get no pages of their own.
    offering = _read("components/OfferingView.tsx")
    assert "Everything around the engine" in offering
    assert "They are not ours" in offering  # honest attribution to makers
    assert "offering-card" in offering

    assert not (ROOT / "components" / "ModelsView.tsx").exists()
    assert not (ROOT / "components" / "ModelView.tsx").exists()

    app_src = _read("App.tsx")
    assert 'pathname === "/offering"' in app_src
    assert 'pathname === "/models"' not in app_src
    assert 'pathname.startsWith("/models/")' not in app_src

    api_src = _read("api.ts")
    assert "modelUrl" not in api_src

    # Showcase still shows the friendly model label — as a plain tag,
    # linking nowhere (the model is not ours to land pages for).
    page = _read("components/ShowcaseView.tsx")
    assert "model_name" in page and "modelUrl" not in page
    assert "/offering" in page
    wall = _read("components/ShowcaseWall.tsx")
    assert "model_name" in wall and 'href="/offering"' in wall

    css = _read("index.css")
    assert ".offering-card" in css and ".model-card" not in css


def test_billing_checkout_handoff_ui():
    # Provider mode: subscribe returns a checkout_url and the card sends
    # the user there; pending checkouts explain themselves.
    card = _read("components/BillingCard.tsx")
    assert "checkout_url" in card
    assert "window.location.assign" in card
    assert "Checkout pending" in card
    assert "checkout_url" in _read("types.ts")


def test_poster_wiring_ui():
    # Posters flow: extraction beside the video -> api -> LazyVideo poster.
    ui = _read("components/ui.tsx")
    assert "poster?: string" in ui and "poster={poster}" in ui
    gallery = _read("components/GalleryView.tsx")
    assert "poster={item.poster}" in gallery and "j.posters" in gallery
    wall = _read("components/ShowcaseWall.tsx")
    assert "poster={j.poster" in wall
    page = _read("components/ShowcaseView.tsx")
    assert "poster={job.poster" in page
