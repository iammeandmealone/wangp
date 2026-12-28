"""Backward-compat shim: our agent was renamed Deepy -> Studio Agent.

Import from app.agent instead. This module simply re-exports it so older
imports (and any external scripts) keep working.
"""
from .agent import *  # noqa: F401,F403
from .agent import (  # noqa: F401
    TOOL_DEFS, TOOL_NAMES, TEMPLATES, MODES,
    create_session, get_session, list_sessions, delete_session,
    agent_upload_dir, handle_message, local_plan, llm_configured,
    make_plan, execute_steps, generate_series_jobs, record_series_message,
)

# old name
deepy_upload_dir = agent_upload_dir
