"""Telegram + Resend notifications. Best effort: a failed alert must never fail a job."""

from __future__ import annotations

import logging

import httpx

from app.core.config import get_settings

log = logging.getLogger(__name__)


async def telegram(text: str) -> bool:
    s = get_settings()
    if not (s.telegram_bot_token and s.telegram_chat_id):
        return False
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(
                f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage",
                json={"chat_id": s.telegram_chat_id, "text": text[:4000], "disable_web_page_preview": True},
            )
        return r.is_success
    except httpx.HTTPError as e:
        log.warning("telegram send failed: %s", e)
        return False


async def email(subject: str, body: str, to: list[str] | None = None) -> bool:
    s = get_settings()
    recipients = to or [a.strip() for a in s.alert_email_to.split(",") if a.strip()]
    if not (s.resend_api_key and recipients):
        return False
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {s.resend_api_key}"},
                json={"from": "Notes & Papers <alerts@resend.dev>", "to": recipients, "subject": subject, "text": body},
            )
        return r.is_success
    except httpx.HTTPError as e:
        log.warning("email send failed: %s", e)
        return False


async def alert(subject: str, body: str = "") -> None:
    """Immediate alert on every configured channel (run failed, source anomaly, storage > 80%...)."""
    log.warning("ALERT %s %s", subject, body)
    await telegram(f"⚠️ {subject}\n{body}".strip())
    await email(f"[Alert] {subject}", body or subject)


async def digest(subject: str, body: str) -> None:
    await telegram(f"{subject}\n\n{body}")
    await email(subject, body)
