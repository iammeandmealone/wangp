"""Outbound mail for account flows (password reset, email verification).

Stdlib SMTP only, configured by env (see config.SMTP_*). When SMTP is not
configured, the senders below return False without attempting a
connection — the caller has already minted + stored the token, so the
auth endpoints behave identically either way (always 200 upstream).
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


def _link(path: str, token: str) -> str:
    base = config.SITE_URL.rstrip("/")
    full = f"{path}?token={token}"
    return f"{base}{full}" if base else full


def _deliver(email: str, subject: str, body: str) -> bool:
    if not smtp_configured():
        return False
    msg = EmailMessage()
    msg["From"] = config.SMTP_FROM
    msg["To"] = email
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=10) as server:
            if config.SMTP_TLS:
                server.starttls()
            if config.SMTP_USER:
                server.login(config.SMTP_USER, config.SMTP_PASSWORD)
            server.send_message(msg)
    except Exception as exc:  # never surface transport errors upstream
        log.warning("email to %s failed: %s", email, exc)
        return False
    return True


def send_password_reset(email: str, token: str) -> bool:
    """Email a password-reset link. True only when accepted by SMTP."""
    link = _link("/reset-password", token)
    body = (
        "We received a request to reset your Antwan password.\n\n"
        f"Reset it here (link valid for 1 hour):\n{link}\n\n"
        "If you did not ask for this, you can ignore this email — "
        "your password stays unchanged.\n"
    )
    return _deliver(email, "Reset your Antwan password", body)


def send_verification_email(email: str, token: str) -> bool:
    """Email an email-verification link. True only when accepted."""
    link = _link("/verify-email", token)
    body = (
        "Welcome to Antwan. Please confirm this email address to "
        "finish setting up your account.\n\n"
        f"Verify here (link valid for 24 hours):\n{link}\n\n"
        "If you did not create an Antwan account, you can ignore this email.\n"
    )
    return _deliver(email, "Verify your Antwan email", body)
