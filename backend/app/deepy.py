"""Backward-compat shim: our agent was renamed Deepy -> Studio Agent -> Oris.

Import from app.oris instead. This module simply re-exports it so older
imports (and any external scripts) keep working. (Not official Deepy —
Oris is our own agent built with Deepy as reference.)
"""
from .oris import *  # noqa: F401,F403
from .oris import (  # noqa: F401
    AGENT_NAME, WORKFLOW, TOOL_DEFS, TOOL_NAMES, TEMPLATES, MODES,
    create_session, get_session, list_sessions, delete_session,
    oris_upload_dir, agent_upload_dir, handle_message, local_plan,
    llm_configured, make_plan, execute_steps, generate_series_jobs,
    record_series_message,
)

# old names
deepy_upload_dir = oris_upload_dir
