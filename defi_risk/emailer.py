"""Gmail SMTP notifier (smtplib + email.message.EmailMessage).

Environment (or the repo-root .env):
    SMTP_HOST           default smtp.gmail.com
    SMTP_PORT           default 465 (SSL)
    SMTP_USER           sender address
    SMTP_PASS           app password (SMTP_APP_PASSWORD is accepted too)
    DIGEST_TO           recipient (defaults to SMTP_USER; ALERT_EMAIL_TO is accepted too)

Privacy: addresses and passwords are never printed. Status lines are generic, and exception
text is replaced by the exception class name, because SMTP errors can echo credentials back.
"""
from __future__ import annotations

import os
import smtplib
import ssl
import time
from email.message import EmailMessage
from pathlib import Path

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
TIMEOUT = 30


def smtp_config() -> dict | None:
    user = os.environ.get("SMTP_USER", "").strip()
    pwd = (os.environ.get("SMTP_PASS") or os.environ.get("SMTP_APP_PASSWORD") or "").strip()
    if "DIGEST_TO" in os.environ:
        to = os.environ["DIGEST_TO"].strip()
    elif "ALERT_EMAIL_TO" in os.environ:
        to = os.environ["ALERT_EMAIL_TO"].strip()
    else:
        to = user
    if not (user and pwd and to):
        return None
    try:
        port = int(os.environ.get("SMTP_PORT") or SMTP_PORT)
    except ValueError:
        port = SMTP_PORT
    host = (os.environ.get("SMTP_HOST") or SMTP_HOST).strip()
    return {"user": user, "password": pwd, "to": to, "host": host, "port": port}


def credentials_present() -> bool:
    return smtp_config() is not None


def digest_subject(now: int | None = None) -> str:
    return f"DeFi Risk Report — {time.strftime('%Y-%m-%d %H:%M', time.gmtime(now or time.time()))} UTC"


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
        with smtplib.SMTP_SSL(cfg["host"], cfg["port"], context=ctx, timeout=TIMEOUT) as server:
            server.login(cfg["user"], cfg["password"])
            server.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        status = f"Email failed ({type(e).__name__})"
        print(status)
        return status
    status = "Email alert sent"
    print(status)
    return status


def executive_summary(stats: dict, launches: list[dict]) -> list[str]:
    """Plain-text executive summary for the email body."""
    sh = stats["shadow"]
    drained = stats.get("drained_pools", 0)
    active = stats.get("active_pools", 0)
    lines = [
        "Executive summary",
        f"  Qualifying pools: {stats['pools_qualifying']}",
        f"  Active vs drained: {active} active, {drained} drained (latest LP kept under 20%)",
        f"  High-risk contract audits (score above 50): {stats['high_risk_audits']}",
        f"  Shadow alerts: {len(stats['alerts'])}",
        "",
        "Top new DefiLlama launches (last 14 days):",
    ]
    if not launches:
        lines.append("  none")
    for r in launches[:5]:
        lines.append(f"  - {r['title'].replace('New protocol listed: ', '')} ({r.get('url') or 'no link'})")
    return lines


def send_digest(pdf_path: Path | str, stats: dict, launches: list[dict],
                now: int | None = None) -> str:
    """Email the PDF with the executive summary. Always sends when configured."""
    return send_summary_if_due(subject=digest_subject(now),
                               lines=executive_summary(stats, launches),
                               attachment=pdf_path, due=True)
