"""End-to-end live dry run for the Voice Demo-Booking Agent.

Verifies:
1. Local SQLite world + all 6 deterministic agent tools (isolated temp DB)
2. Anthropic API key + configured ANTHROPIC_MODEL (`claude-sonnet-5-5`)
3. LiveKit Cloud credentials (`LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`)
4. Future AGI TraceAI configuration status (`FI_API_KEY`, `FI_SECRET_KEY`)
5. LiveKit worker process boot + `registered worker` confirmation

Usage:
    .venv/bin/python scripts/dry_run.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import anthropic as anthropic_sdk
from dotenv import load_dotenv
from livekit import api as livekit_api

from voice_demo_agent.integrations.google_calendar import GoogleCalendarClient
from voice_demo_agent.integrations.slack import SlackSalesNotifier
from voice_demo_agent.tools import DemoBookingService


def check_tools_offline() -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        svc = DemoBookingService(
            db_path=Path(tmp) / "dry_run.sqlite",
            calendar_client=GoogleCalendarClient(calendar_id="", access_token=""),
            slack_notifier=SlackSalesNotifier(webhook_url="", bot_token="", channel_id=""),
        )
        c = svc.record_consent(call_id="dry-1", consent_granted=True, caller_name="Dry Run")
        faq = svc.search_product_faq(query="voice tracing latency livekit")
        lead = svc.save_caller_qualification(
            call_id="dry-1",
            full_name="Dry Run Caller",
            work_email="caller@northstar.example",
            company="Northstar",
            role="CTO",
            team_size=25,
            use_case="LiveKit voice observability",
            timeline="immediate",
            primary_stack="LiveKit Agents",
        )
        slots = svc.list_available_slots(date="2026-12-10")
        booking = svc.book_demo(
            call_id="dry-1",
            slot_id=slots["slots"][0]["slot_id"],
            lead_id=lead["lead_id"],
            notes="Dry run verification",
        )
        summary = svc.send_sales_summary(
            call_id="dry-1",
            outcome="demo_booked",
            lead_id=lead["lead_id"],
            booking_id=booking["booking_id"],
            summary="Dry run end-to-end tool flow succeeded.",
            key_questions=["How does LiveKit voice tracing work?"],
        )
        ok = all(x["ok"] for x in (c, faq, lead, slots, booking, summary))
        return {"ok": ok, "confirmation_code": booking.get("confirmation_code")}


def check_anthropic() -> dict:
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5").strip()
    if not api_key:
        return {"ok": False, "error": "ANTHROPIC_API_KEY is empty"}
    client = anthropic_sdk.Anthropic(api_key=api_key)
    t0 = time.perf_counter()
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=24,
            messages=[{"role": "user", "content": "Reply with exactly: READY"}],
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        text = "".join(
            block.text for block in resp.content if getattr(block, "type", "") == "text"
        ).strip()
        return {"ok": True, "model": resp.model, "reply": text, "latency_ms": elapsed_ms}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "model": model, "error": str(exc)}


async def check_livekit_api() -> dict:
    url = os.environ.get("LIVEKIT_URL", "").strip()
    key = os.environ.get("LIVEKIT_API_KEY", "").strip()
    secret = os.environ.get("LIVEKIT_API_SECRET", "").strip()
    if not (url and key and secret):
        return {"ok": False, "error": "Missing LIVEKIT_URL / LIVEKIT_API_KEY / LIVEKIT_API_SECRET"}
    http_url = url.replace("wss://", "https://").replace("ws://", "http://")
    lk = livekit_api.LiveKitAPI(url=http_url, api_key=key, api_secret=secret)
    try:
        rooms = await lk.room.list_rooms(livekit_api.ListRoomsRequest())
        return {
            "ok": True,
            "livekit_url": url,
            "active_rooms": len(rooms.rooms),
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "livekit_url": url, "error": str(exc)}
    finally:
        await lk.aclose()


def check_worker_registration(timeout_seconds: float = 15.0) -> dict:
    """Spawn `agent.py start`, wait for `registered worker`, then terminate cleanly."""
    proc = subprocess.Popen(
        [sys.executable, str(ROOT_DIR / "agent.py"), "start"],
        cwd=str(ROOT_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    lines: list[str] = []
    registered = False
    deadline = time.monotonic() + timeout_seconds
    try:
        assert proc.stdout is not None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            line = proc.stdout.readline()
            if not line:
                time.sleep(0.1)
                continue
            clean = line.rstrip()
            lines.append(clean)
            if "registered worker" in clean.lower():
                registered = True
                break
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    return {
        "ok": registered,
        "agent_name": os.environ.get("LIVEKIT_AGENT_NAME", "voice-demo-booking-agent"),
        "tail_logs": lines[-8:],
    }


async def _run() -> int:
    load_dotenv(ROOT_DIR / ".env")
    results = {
        "tools_offline": check_tools_offline(),
        "anthropic": check_anthropic(),
        "livekit_api": await check_livekit_api(),
        "traceai_keys_present": bool(
            os.environ.get("FI_API_KEY", "").strip()
            and os.environ.get("FI_SECRET_KEY", "").strip()
        ),
        "worker_registration": check_worker_registration(),
    }
    print(json.dumps(results, indent=2))
    all_ok = (
        results["tools_offline"]["ok"]
        and results["anthropic"]["ok"]
        and results["livekit_api"]["ok"]
        and results["worker_registration"]["ok"]
    )
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_run()))
