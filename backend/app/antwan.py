"""Backward-compat shim: the agent was briefly named Antwan.

Antwan is now the app name; its model is Oris (app.oris). Import from
app.oris instead — this module simply re-exports it so older imports
(and any external scripts) keep working.
"""

from .oris import *  # noqa: F401,F403
from .oris import (  # noqa: F401
    AGENT_NAME,
    WORKFLOW,
    TOOL_DEFS,
    TOOL_NAMES,
    TEMPLATES,
    MODES,
    create_session,
    get_session,
    list_sessions,
    delete_session,
    oris_upload_dir,
    antwan_upload_dir,
    agent_upload_dir,
    handle_message,
    MODEL,
    llm_configured,
    make_plan,
    run_agent_loop,
    execute_steps,
    generate_series_jobs,
    record_series_message,
)
