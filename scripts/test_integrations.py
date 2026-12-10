"""Smoke-test personal Slack and Google Calendar credentials from `.env`.

Usage:
    python scripts/test_integrations.py
    python scripts/test_integrations.py --check-slack-token
    python scripts/test_integrations.py --create-test-event
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import httpx
from dotenv import load_dotenv

from voice_demo_agent.integrations.google_calendar import GoogleCalendarClient
from voice_demo_agent.integrations.slack import SlackSalesNotifier


def _check_slack_token() -> None:
    token = os.environ.get("SLACK_BOT_TOKEN", "").strip()
    if not token:
        print("SLACK_BOT_TOKEN is not set in .env")
        return
    resp = httpx.post(
        "https://slack.com/api/auth.test",
        headers={"Authorization": f"Bearer {token}"},
        timeout=8.0,
    )
    body = resp.json()
    scopes = resp.headers.get("x-oauth-scopes", "")
    print(
        json.dumps(
            {
                "ok": body.get("ok"),
                "error": body.get("error"),
                "team": body.get("team"),
                "user": body.get("user"),
                "app_id": body.get("app_id"),
                "scopes": [s.strip() for s in scopes.split(",") if s.strip()],
            },
            indent=2,
        )
    )


def main() -> int:
    load_dotenv(ROOT_DIR / ".env")
    parser = argparse.ArgumentParser(description="Verify personal Slack & Google Calendar creds.")
    parser.add_argument(
        "--check-slack-token",
        action="store_true",
        help="Verify SLACK_BOT_TOKEN via auth.test and print granted scopes.",
    )
    parser.add_argument(
        "--create-test-event",
        action="store_true",
        help="Also create a 15-minute test event on Google Calendar tomorrow.",
    )
    args = parser.parse_args()

    if args.check_slack_token:
        _check_slack_token()
        return 0

    slack = SlackSalesNotifier()
    cal = GoogleCalendarClient()

    print("=== Slack ===")
    if not slack.is_configured:
        print("NOT CONFIGURED: set SLACK_WEBHOOK_URL or (SLACK_BOT_TOKEN + SLACK_CHANNEL_ID) in .env")
    else:
        res = slack.send_summary(
            outcome="follow_up_needed",
            summary_text="Test ping from Voice Demo-Booking Agent — Slack delivery is wired!",
            key_questions=["Does live Slack delivery work?"],
        )
        print(json.dumps(res.__dict__, indent=2))

    print("\n=== Google Calendar ===")
    if not cal.is_configured:
        print(
            "NOT CONFIGURED: set GOOGLE_CALENDAR_ID plus GOOGLE_CALENDAR_ACCESS_TOKEN "
            "or (GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN) in .env"
        )
    else:
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        probe_slot = {
            "slot_id": "probe-slot",
            "start_iso": (now + timedelta(days=1)).isoformat(),
            "end_iso": (now + timedelta(days=1, minutes=30)).isoformat(),
        }
        free = cal.filter_busy_slots([probe_slot])
        print(f"FreeBusy check succeeded (probe slot free: {bool(free)})")
        if args.create_test_event:
            test_attendee = os.environ.get("DEMO_HOST_EMAIL", "").strip()
            evt = cal.create_demo_event(
                summary="Future AGI Voice Agent — Test Demo Event",
                description="Created by scripts/test_integrations.py to verify Google Calendar sync.",
                start_iso=probe_slot["start_iso"],
                end_iso=probe_slot["end_iso"],
                timezone="UTC",
                attendee_email=test_attendee,
                host_email="",
            )
            print(json.dumps(evt.__dict__, indent=2))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
