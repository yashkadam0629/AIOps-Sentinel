"""Engineer notifications by email and Slack webhook.

Both channels are off until configured in .env. Every notification is also logged
and published on the event bus, so it appears in the incident timeline even when
no external channel is set up.
"""

from __future__ import annotations

from email.message import EmailMessage
from typing import Literal

import httpx

from backend.config import get_settings
from backend.events.event_bus import AgentEvent, get_event_bus
from backend.utils.logger import get_logger

logger = get_logger(__name__)

Kind = Literal["critical_incident", "approval_requested", "recovered", "remediation_failed", "escalated"]
ICONS = {"critical_incident": ":rotating_light:", "approval_requested": ":raised_hand:", "recovered": ":white_check_mark:",
         "remediation_failed": ":x:", "escalated": ":sos:"}


async def notify(kind: Kind, title: str, body: str, *, incident_id: str | None = None, link: str | None = None) -> list[str]:
    """Send on every configured channel. Returns the channels that accepted the message."""
    settings = get_settings()
    sent: list[str] = []
    text = f"{title}\n{body}" + (f"\n{link}" if link else "")
    logger.info("notification [%s] %s", kind, title)

    webhook = settings.slack_webhook_url.get_secret_value()
    if webhook:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.post(webhook, json={"text": f"{ICONS.get(kind, '')} *{title}*\n{body}"
                                                                     + (f"\n<{link}|Open in AIOps Sentinel>" if link else "")})
                response.raise_for_status()
            sent.append("slack")
        except Exception as exc:
            logger.warning("Slack notification failed: %s", type(exc).__name__)

    if settings.smtp_host and settings.notify_email_to and settings.smtp_from:
        try:
            import aiosmtplib

            message = EmailMessage()
            message["From"] = settings.smtp_from
            message["To"] = settings.notify_email_to
            message["Subject"] = f"[AIOps Sentinel] {title}"
            message.set_content(text)
            await aiosmtplib.send(
                message, hostname=settings.smtp_host, port=settings.smtp_port,
                username=settings.smtp_user or None,
                password=settings.smtp_password.get_secret_value() or None,
                start_tls=settings.smtp_port == 587, timeout=10,
            )
            sent.append("email")
        except Exception as exc:
            logger.warning("Email notification failed: %s", type(exc).__name__)

    await get_event_bus().publish(AgentEvent(
        incident_id=incident_id, event_type="notification", summary=f"Notification ({kind}): {title}"[:300],
        data={"kind": kind, "channels": sent or ["log"]},
    ))
    return sent
