"""Outbound mail for account flows (password reset).

Stdlib SMTP only, configured by env (see config.SMTP_*). When SMTP is not
configured, send_password_reset() returns False without attempting a
connection — the caller has already minted + stored the reset token, so
forgot-password behaves identically either way (always 200 upstream).
Delivery failures are logged and swallowed: the endpoint must never 500
or reveal whether an account exists.
"""

from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from . import config

log = logging.getLogger("antwan.mailer")


def smtp_configured() -> bool:
    return bool(config.SMTP_HOST and config.SMTP_FROM)


def _reset_link(token: str) -> str:
    base = config.SITE_URL.rstrip("/")
    path = f"/reset-password?token={token}"
    return f"{base}{path}" if base else path


def send_password_reset(email: str, token: str) -> bool:
    """Email a reset link. True only when the message was accepted."""
    if not smtp_configured():
        return False
    msg = EmailMessage()
    msg["From"] = config.SMTP_FROM
    msg["To"] = email
    msg["Subject"] = "Reset your Antwan password"
    link = _reset_link(token)
    msg.set_content(
        "We received a request to reset your Antwan password.\n\n"
        f"Reset it here (link valid for 1 hour):\n{link}\n\n"
        "If you did not ask for this, you can ignore this email — "
        "your password stays unchanged.\n"
    )
    try:
        with smtplib.SMTP(
            config.SMTP_HOST, config.SMTP_PORT, timeout=10
        ) as server:
            if config.SMTP_TLS:
                server.starttls()
            if config.SMTP_USER:
                server.login(config.SMTP_USER, config.SMTP_PASSWORD)
            server.send_message(msg)
    except Exception as exc:  # never surface transport errors upstream
        log.warning("password reset email to %s failed: %s", email, exc)
        return False
    return True
