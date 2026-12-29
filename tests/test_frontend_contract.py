"""Guards the seams between the React client and the FastAPI routes.

A frontend URL that no backend route serves fails silently at runtime
(the chat just never answers), so pin the ones the UI depends on.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = (ROOT / "backend/app/main.py").read_text()
STORE = (ROOT / "frontend/src/store/useAntwanCore.js").read_text()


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
