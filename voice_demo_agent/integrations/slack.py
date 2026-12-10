"""Optional Slack notifier for post-call sales summaries.

Supports two live delivery modes:
1. Incoming Webhook: ``SLACK_WEBHOOK_URL`` (simplest for personal channels or DMs)
2. Slack Bot Token: ``SLACK_BOT_TOKEN`` + ``SLACK_CHANNEL_ID`` (calls ``chat.postMessage``;
   ``SLACK_CHANNEL_ID`` can be a channel ID like ``C0123...`` or your own Slack User ID
   like ``U0123...`` to DM yourself directly)

When neither is configured (offline / Future AGI RL sandbox runs), returns
``delivered=False`` cleanly while the summary remains persisted in SQLite.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Sequence

import httpx

logger = logging.getLogger(__name__)

DEFAULT_SLACK_API_BASE = "https://slack.com/api"


@dataclass(frozen=True)
class SlackDeliveryResult:
    delivered: bool
    channel: str
    error: str = ""


class SlackSalesNotifier:
    """Posts structured voice call summaries to Slack via Webhook or Bot Token."""

    def __init__(
        self,
        *,
        webhook_url: str | None = None,
        bot_token: str | None = None,
        channel_id: str | None = None,
        channel: str | None = None,
        api_base: str | None = None,
        timeout_seconds: float = 6.0,
    ) -> None:
        self.webhook_url = (
            webhook_url
            if webhook_url is not None
            else os.environ.get("SLACK_WEBHOOK_URL", "").strip()
        )
        self.bot_token = (
            bot_token
            if bot_token is not None
            else os.environ.get("SLACK_BOT_TOKEN", "").strip()
        )
        self.channel_id = (
            channel_id
            if channel_id is not None
            else os.environ.get("SLACK_CHANNEL_ID", "").strip()
        )
        self.channel = (
            channel
            if channel is not None
            else (
                self.channel_id
                or os.environ.get("SLACK_SALES_CHANNEL", "").strip()
                or "#sales-demos"
            )
        )
        self.api_base = (
            api_base
            or os.environ.get("SLACK_API_BASE", "").strip()
            or DEFAULT_SLACK_API_BASE
        ).rstrip("/")
        self.timeout_seconds = timeout_seconds

    @property
    def is_configured(self) -> bool:
        return bool(self.webhook_url or (self.bot_token and self.channel_id))

    def send_summary(
        self,
        *,
        outcome: str,
        summary_text: str,
        lead: dict[str, Any] | None = None,
        booking: dict[str, Any] | None = None,
        key_questions: Sequence[str] = (),
    ) -> SlackDeliveryResult:
        """Send a sales summary payload if Slack webhook or bot credentials are set."""
        if not self.is_configured:
            return SlackDeliveryResult(delivered=False, channel=self.channel)

        lines = [
            f"*Voice Demo-Booking Call Summary* (`{outcome}`)",
        ]
        if lead:
            lines.append(
                f"*Caller:* {lead['full_name']} ({lead['role']}, {lead['company']}) "
                f"<{lead['work_email']}> | Team: {lead['team_size']} | "
                f"Status: `{lead['qualification_status']}` | Timeline: `{lead['timeline']}`"
            )
        if booking:
            lines.append(
                f"*Demo Booked:* `{booking['confirmation_code']}` — "
                f"{booking['start_iso']} ({booking['timezone']}) with {booking['host_name']}"
            )
            if booking.get("meeting_link"):
                lines.append(f"*Meeting Link:* {booking['meeting_link']}")
        lines.append(f"*Summary:* {summary_text}")
        if key_questions:
            bullet_lines = "\n".join(f"• {q}" for q in key_questions)
            lines.append(f"*Key Questions:*\n{bullet_lines}")
        text = "\n".join(lines)

        try:
            if self.webhook_url:
                response = httpx.post(
                    self.webhook_url,
                    json={"text": text},
                    timeout=self.timeout_seconds,
                )
                response.raise_for_status()
                return SlackDeliveryResult(delivered=True, channel=self.channel)

            response = httpx.post(
                f"{self.api_base}/chat.postMessage",
                json={"channel": self.channel_id, "text": text},
                headers={
                    "Authorization": f"Bearer {self.bot_token}",
                    "Content-Type": "application/json",
                },
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            body = response.json()
            if not body.get("ok"):
                return SlackDeliveryResult(
                    delivered=False,
                    channel=self.channel,
                    error=str(body.get("error") or "slack_api_error"),
                )
            return SlackDeliveryResult(delivered=True, channel=self.channel)
        except Exception as exc:  # noqa: BLE001 - caller keeps SQLite record intact
            logger.warning("Slack sales summary delivery failed: %s", exc)
            return SlackDeliveryResult(
                delivered=False, channel=self.channel, error=str(exc)
            )
