"""Optional Google Calendar REST API adapter (FreeBusy check + event creation).

Supports two auth modes so personal calendars stay working without hourly token churn:
1. Direct bearer token: ``GOOGLE_CALENDAR_ACCESS_TOKEN``
2. OAuth refresh flow: ``GOOGLE_CLIENT_ID`` + ``GOOGLE_CLIENT_SECRET`` + ``GOOGLE_REFRESH_TOKEN``

When credentials are unset (offline tests or Future AGI RL sandbox runs),
``is_configured`` is ``False`` and the local SQLite calendar is the sole source
of truth.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Sequence

import httpx

logger = logging.getLogger(__name__)

DEFAULT_CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"
DEFAULT_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"


@dataclass(frozen=True)
class CalendarSyncResult:
    synced: bool
    event_id: str = ""
    meeting_link: str = ""
    error: str = ""


class GoogleCalendarClient:
    """Thin HTTP client for Google Calendar v3 FreeBusy and event creation."""

    def __init__(
        self,
        *,
        api_base: str | None = None,
        token_url: str | None = None,
        calendar_id: str | None = None,
        access_token: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        refresh_token: str | None = None,
        timeout_seconds: float = 8.0,
    ) -> None:
        self.api_base = (
            api_base
            or os.environ.get("GOOGLE_CALENDAR_API_BASE", "").strip()
            or DEFAULT_CALENDAR_API_BASE
        ).rstrip("/")
        self.token_url = (
            token_url
            or os.environ.get("GOOGLE_OAUTH_TOKEN_URL", "").strip()
            or DEFAULT_OAUTH_TOKEN_URL
        )
        self.calendar_id = (
            calendar_id
            if calendar_id is not None
            else (os.environ.get("GOOGLE_CALENDAR_ID", "").strip() or "")
        )
        self.access_token = (
            access_token
            if access_token is not None
            else os.environ.get("GOOGLE_CALENDAR_ACCESS_TOKEN", "").strip()
        )
        self.client_id = (
            client_id
            if client_id is not None
            else os.environ.get("GOOGLE_CLIENT_ID", "").strip()
        )
        self.client_secret = (
            client_secret
            if client_secret is not None
            else os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
        )
        self.refresh_token = (
            refresh_token
            if refresh_token is not None
            else os.environ.get("GOOGLE_REFRESH_TOKEN", "").strip()
        )
        self.timeout_seconds = timeout_seconds
        self._token_expires_at: float = 0.0

    @property
    def _has_oauth_refresh(self) -> bool:
        return bool(self.client_id and self.client_secret and self.refresh_token)

    @property
    def is_configured(self) -> bool:
        return bool(self.calendar_id and (self.access_token or self._has_oauth_refresh))

    def _get_bearer_token(self) -> str:
        # Use a static access token directly when no refresh flow is configured,
        # or reuse a refreshed token while it still has >60s of lifetime left.
        if self.access_token and (
            not self._has_oauth_refresh or time.monotonic() < self._token_expires_at - 60.0
        ):
            return self.access_token
        if not self._has_oauth_refresh:
            return ""
        response = httpx.post(
            self.token_url,
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        body = response.json()
        token = str(body.get("access_token") or "")
        expires_in = float(body.get("expires_in") or 3600)
        if token:
            self.access_token = token
            self._token_expires_at = time.monotonic() + expires_in
        return token

    def filter_busy_slots(self, slots: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """Remove slots that overlap busy windows on Google Calendar (best-effort)."""
        slot_list = list(slots)
        if not self.is_configured or not slot_list:
            return slot_list

        try:
            token = self._get_bearer_token()
            if not token:
                return slot_list

            starts = [datetime.fromisoformat(s["start_iso"]) for s in slot_list]
            ends = [datetime.fromisoformat(s["end_iso"]) for s in slot_list]
            payload = {
                "timeMin": min(starts).isoformat(),
                "timeMax": max(ends).isoformat(),
                "items": [{"id": self.calendar_id}],
            }
            response = httpx.post(
                f"{self.api_base}/freeBusy",
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            busy_windows = (
                response.json()
                .get("calendars", {})
                .get(self.calendar_id, {})
                .get("busy", [])
            )
            parsed_busy = [
                (
                    datetime.fromisoformat(w["start"].replace("Z", "+00:00")),
                    datetime.fromisoformat(w["end"].replace("Z", "+00:00")),
                )
                for w in busy_windows
                if w.get("start") and w.get("end")
            ]
            if not parsed_busy:
                return slot_list

            free_slots: list[dict[str, Any]] = []
            for slot in slot_list:
                s_start = datetime.fromisoformat(slot["start_iso"])
                s_end = datetime.fromisoformat(slot["end_iso"])
                overlaps = any(
                    s_start < b_end and s_end > b_start for b_start, b_end in parsed_busy
                )
                if not overlaps:
                    free_slots.append(slot)
            return free_slots
        except Exception as exc:  # noqa: BLE001 - fall back cleanly to local slots
            logger.warning("Google Calendar FreeBusy lookup failed: %s", exc)
            return slot_list

    def create_demo_event(
        self,
        *,
        summary: str,
        description: str,
        start_iso: str,
        end_iso: str,
        timezone: str,
        attendee_email: str,
        host_email: str,
    ) -> CalendarSyncResult:
        """Create a Google Calendar event if credentials are configured."""
        if not self.is_configured:
            return CalendarSyncResult(synced=False)

        url = f"{self.api_base}/calendars/{self.calendar_id}/events"
        attendees = []
        if attendee_email:
            attendees.append({"email": attendee_email})
        if host_email and host_email.lower() != attendee_email.lower():
            attendees.append({"email": host_email})

        payload: dict[str, Any] = {
            "summary": summary,
            "description": description,
            "start": {"dateTime": start_iso, "timeZone": timezone},
            "end": {"dateTime": end_iso, "timeZone": timezone},
        }
        if attendees:
            payload["attendees"] = attendees
        try:
            token = self._get_bearer_token()
            if not token:
                return CalendarSyncResult(synced=False, error="missing_access_token")
            response = httpx.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            body = response.json()
            return CalendarSyncResult(
                synced=True,
                event_id=str(body.get("id") or ""),
                meeting_link=str(
                    body.get("hangoutLink") or body.get("htmlLink") or ""
                ),
            )
        except Exception as exc:  # noqa: BLE001 - caller handles fallback cleanly
            logger.warning("Google Calendar sync failed: %s", exc)
            return CalendarSyncResult(synced=False, error=str(exc))
