"""Guards the seams between the React client and the FastAPI routes.

A frontend URL that no backend route serves fails silently at runtime
(the chat just never answers), so pin the ones the UI depends on.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = (ROOT / "backend/app/main.py").read_text()
STORE = (ROOT / "frontend/src/store/useAntwanCore.ts").read_text()


def test_chat_stream_route_exists_for_frontend():
    # Frontend posts to /api/oris/sessions/{id}/messages/stream.
    assert '@app.post("/api/oris/sessions/{session_id}/messages/stream")' in MAIN
    assert "/messages/stream`" in STORE
    assert "/api/oris/chat/stream" not in STORE


def test_stream_events_match_backend_shape():
    # Backend emits: thought{text}, tool{step.tool}, final{text}.
    assert 'evt.type === "final" && evt.text' in STORE
    assert "evt.step?.tool" in STORE
    assert 'type": "final", "text"' in (ROOT / "backend/app/oris.py").read_text()


def test_jobs_stream_route_exists_for_frontend():
    assert '@app.get("/api/jobs/stream")' in MAIN
    assert "/api/jobs/stream" in STORE


def test_nodes_client_paths_match_routes():
    api_js = (ROOT / "frontend/src/api.ts").read_text()
    for route in (
        "/api/nodes/kinds",
        "/api/nodes/check",
        "/api/nodes/graphs",
        "/api/nodes/runs/",
        "/run`",
    ):
        assert route in api_js, route
    for method in (
        '@app.get("/api/nodes/kinds")',
        '@app.post("/api/nodes/check")',
        '@app.post("/api/nodes/graphs", status_code=201)',
        '@app.post("/api/nodes/graphs/{graph_id}/run", status_code=202)',
        '@app.get("/api/nodes/runs/{run_id}")',
    ):
        assert method in MAIN, method


def test_flow_tab_is_wired():
    app = (ROOT / "frontend/src/App.tsx").read_text()
    assert 'key: "nodes"' in app and "NodesView" in app
    assert "Flow" in app


def test_flow_editor_is_magnetic_and_id_based():
    view = (ROOT / "frontend/src/components/NodesView.tsx").read_text()
    # drag-to-reorder through framer-motion, driven by a grip handle
    assert "Reorder.Group" in view and "Reorder.Item" in view
    assert "useDragControls" in view and "controls.start(e.nativeEvent)" in view
    # blocks carry stable ids, so animations and edits follow the block
    assert "newId()" in view and "block.id" in view
    # fixed ends are never part of the reorderable middle
    assert "splitStack" in view and "joinStack" in view
    # Finish and the hat stay fixed; Run needs a valid stack
    assert "disabled={!verdict.ok" in view


def test_long_press_drag_is_wired_with_guards():
    view = (ROOT / "frontend/src/components/NodesView.tsx").read_text()
    assert "HOLD_MS" in view and "HOLD_SLOP_PX" in view
    # a press on a field or button never starts a drag
    assert "NOT_DRAGGABLE" in view and "closest(NOT_DRAGGABLE)" in view
    # moving before the hold completes cancels it, so page scrolling still works
    assert "cancelHold" in view and "onPointerMove={onPressMove}" in view


def test_flow_shows_its_output_inline():
    view = (ROOT / "frontend/src/components/NodesView.tsx").read_text()
    assert "api.nodeOutputUrl(run.id)" in view and "nodes-preview" in view
    api_js = (ROOT / "frontend/src/api.ts").read_text()
    assert "/api/nodes/runs/${encodeURIComponent(id)}/output" in api_js
    assert '@app.get("/api/nodes/runs/{run_id}/output")' in MAIN


def test_views_use_output_names_not_stripped_outputs():
    # The jobs list strips `outputs` (see _public_job) and exposes `output_names`.
    # Reading `outputs` in the UI silently hid every video, so guard it here.
    for rel in ("GalleryView.tsx", "JobsView.tsx", "OrisView.tsx"):
        src = (ROOT / "frontend/src/components" / rel).read_text()
        assert ".outputs" not in src, rel
        assert "output_names" in src, rel


def test_app_uses_url_routes_for_every_page():
    app = (ROOT / "frontend/src/App.tsx").read_text()
    assert "<Routes>" in app and 'path="/jobs"' in app and 'path="/flow"' in app
    assert 'path="*"' in app  # unknown client paths land on Oris, not a blank page
    main = (ROOT / "frontend/src/main.tsx").read_text()
    assert "<BrowserRouter>" in main


def test_server_state_goes_through_react_query():
    store = (ROOT / "frontend/src/store/useAntwanCore.ts").read_text()
    # reads are queries, writes are mutations, SSE writes into the jobs cache
    assert "useQuery(" in store and "useMutation(" in store
    assert 'setQueryData<Job[]>(["jobs", ...scope]' in store
    # cache keys carry the instance and access key so switching starts clean
    assert 'queryKey: ["jobs", ...scope]' in store
    main = (ROOT / "frontend/src/main.tsx").read_text()
    assert "QueryClientProvider" in main


def test_api_client_classifies_errors_and_retries_only_reads():
    api = (ROOT / "frontend/src/api.ts").read_text()
    assert "class ApiError extends Error" in api
    # only GET retries; a write is never sent twice
    assert 'method === "GET" ? 3 : 1' in api
    # gateway blips are retryable, client errors are not
    assert "RETRY_STATUS = new Set([502, 503, 504])" in api
    # a missing or wrong key is announced, so the app can send you to Setup
    assert "AUTH_REQUIRED_EVENT" in api and "status === 401" in api
    # the unified error body is read, falling back to FastAPI's detail
    assert "error?.message" in api and "data?.detail" in api


def test_app_explains_api_failures_once():
    app = (ROOT / "frontend/src/App.tsx").read_text()
    assert "AUTH_REQUIRED_EVENT" in app and 'navigate("/setup")' in app
    # keyed toasts update in place instead of stacking on every poll
    assert "message.error({ key" in app
    main = (ROOT / "frontend/src/main.tsx").read_text()
    assert "QueryCache" in main and "API_ERROR_EVENT" in main


def test_frontend_imports_are_extensionless():
    # House style is extensionless relative imports ("./components/CreateView"):
    # tsconfig sets allowImportingTsExtensions=false, so a ".tsx" specifier is
    # TS5097, and a ".jsx" specifier only resolves via tsc's JS->TS extension
    # substitution, rotting silently if a file is ever renamed.
    src = ROOT / "frontend" / "src"
    ts_ext = re.compile(r"""(?:from|import)\s+["'][^"']*\.tsx?(?=["'])""")
    for path in sorted(src.rglob("*")):
        if path.suffix in {".ts", ".tsx", ".css"}:
            text = path.read_text(encoding="utf-8")
            assert (
                ".jsx" not in text
            ), f"stale .jsx reference in {path.relative_to(ROOT)}"
            assert not ts_ext.search(
                text
            ), f"extensioned import in {path.relative_to(ROOT)}"


def test_every_backend_error_status_the_ui_can_meet_has_a_sentence():
    """New 4xx/5xx answers must not surface as "Request failed (507)".

    429 (rate limited) and 507 (disk full) are new, actionable states.
    """
    api = (ROOT / "frontend/src/api.ts").read_text(encoding="utf-8")
    for status in ("413", "429", "507"):
        assert f"  {status}:" in api, f"no friendly message for {status}"
    assert "disk is full" in api
