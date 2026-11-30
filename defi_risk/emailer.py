"""Gmail SMTP notifier (smtplib, SSL on port 465).

Configuration comes from the environment or the repo-root .env:
    SMTP_USER           sender Gmail address
    SMTP_APP_PASSWORD   Gmail app password
    ALERT_EMAIL_TO      recipient address

Privacy: this module never prints or logs SMTP_USER, ALERT_EMAIL_TO, or the password.
Status lines are generic. Exception text is not printed, only the exception class name,
because SMTP error messages can echo addresses back.
"""
from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
TIMEOUT = 30


def smtp_config() -> dict | None:
    user = os.environ.get("SMTP_USER", "").strip()
    pwd = os.environ.get("SMTP_APP_PASSWORD", "").strip()
    to = os.environ.get("ALERT_EMAIL_TO", "").strip()
    if not (user and pwd and to):
        return None
    return {"user": user, "password": pwd, "to": to}


def build_message(cfg: dict, subject: str, lines: list[str],
                  attachment: Path | str | None = None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = cfg["user"]
    msg["To"] = cfg["to"]
    msg["Subject"] = subject
    msg.set_content("\n".join(lines) + "\n\nTriage output only. Not investment advice.\n")
    if attachment is not None:
        path = Path(attachment)
        msg.add_attachment(path.read_bytes(), maintype="application", subtype="pdf",
                           filename=path.name)
    return msg


def send_summary_if_due(subject: str, lines: list[str], attachment: Path | str | None = None,
                        due: bool = True) -> str:
    """Send when due and configured. Returns a generic status line (also printed)."""
    if not due:
        status = "Email not due (no alert conditions)"
        print(status)
        return status
    cfg = smtp_config()
    if cfg is None:
        status = "Email skipped (SMTP not configured)"
        print(status)
        return status
    try:
        msg = build_message(cfg, subject, lines, attachment)
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ctx, timeout=TIMEOUT) as server:
            server.login(cfg["user"], cfg["password"])
            server.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        status = f"Email failed ({type(e).__name__})"
        print(status)
        return status
    status = "Email alert sent"
    print(status)
    return status
