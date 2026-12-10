"""Run one real end-to-end multi-turn call through LiveKit's AgentSession.

Uses:
- Exact `VoiceDemoBookingAgent` from `agent.py`
- Real Anthropic `claude-sonnet-5-5` via `livekit.plugins.anthropic.LLM`
- Real `GoogleCalendarClient` (FreeBusy + live Google Calendar event creation)
- Real `SlackSalesNotifier` (live Slack sales summary delivery)
- Fresh isolated SQLite database per run so every tool call starts clean

Usage:
    .venv/bin/python scripts/run_live_call_sim.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from dotenv import load_dotenv
from livekit.agents import AgentSession
from livekit.agents.llm import ChatContext
from livekit.plugins import anthropic

from agent import VoiceDemoBookingAgent
from voice_demo_agent.prompts import RECORDING_CONSENT_GREETING, SYSTEM_PROMPT
from voice_demo_agent.tools import DemoBookingService


def _format_event(ev: object) -> dict | None:
    ev_type = getattr(ev, "type", type(ev).__name__)
    item = getattr(ev, "item", None)
    if ev_type == "message" and item is not None:
        role = getattr(item, "role", "")
        text = getattr(item, "text_content", None)
        if callable(text):
            text = text()
        if not text:
            content = getattr(item, "content", "")
            text = " ".join(str(c) for c in content) if isinstance(content, list) else str(content)
        return {"type": "message", "role": role, "text": str(text).strip()}
    if ev_type == "function_call" and item is not None:
        return {
            "type": "tool_call",
            "name": getattr(item, "name", ""),
            "arguments": getattr(item, "arguments", ""),
        }
    if ev_type == "function_call_output" and item is not None:
        return {
            "type": "tool_output",
            "name": getattr(item, "name", ""),
            "output": getattr(item, "output", ""),
            "is_error": getattr(item, "is_error", False),
        }
    return None


async def run_one_live_call() -> int:
    load_dotenv(ROOT_DIR / ".env")
    host_email = os.environ.get("DEMO_HOST_EMAIL", "").strip() or "cdileepkumar22@gmail.com"
    model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5").strip()

    caller_turns = [
        "Yes, recording is completely fine. Before we book, can you tell me how Future AGI traces voice agents and turn latency?",
        (
            f"Awesome, I'd love to book a demo. My name is Dileep Kumar, work email {host_email}, "
            "I'm an Engineering Lead at Future AGI Showcase with a team of 20 engineers. "
            "We're building a LiveKit voice agent and want voice tracing and 20-persona simulation immediately."
        ),
        "What demo slots do you have open on December 11, 2026?",
        "Let's book the 10:00 AM Pacific slot on December 11, 2026. Please note we want to focus on LiveKit voice tracing and audio evals.",
        "That sounds great, thanks Riley! Please send the summary over to sales and we're all set.",
    ]

    with tempfile.TemporaryDirectory() as tmp:
        service = DemoBookingService(db_path=Path(tmp) / "live_call.sqlite")
        agent = VoiceDemoBookingAgent(call_id="live-demo-call-01", service=service)

        initial_ctx = ChatContext()
        initial_ctx.add_message(role="system", content=SYSTEM_PROMPT)
        initial_ctx.add_message(role="assistant", content=RECORDING_CONSENT_GREETING)
        await agent.update_chat_ctx(initial_ctx)

        print(f"AGENT (greeting): {RECORDING_CONSENT_GREETING}\n")

        llm = anthropic.LLM(
            model=model,
            api_key=os.environ.get("ANTHROPIC_API_KEY"),
        )

        tool_trace: list[dict] = []
        turn_latencies_ms: list[float] = []

        async with AgentSession(llm=llm) as session:
            await session.start(agent=agent)

            for idx, user_text in enumerate(caller_turns, start=1):
                print(f"CALLER (turn {idx}): {user_text}")
                t0 = time.perf_counter()
                result = await session.run(user_input=user_text)
                elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                turn_latencies_ms.append(elapsed_ms)

                for ev in result.events:
                    formatted = _format_event(ev)
                    if not formatted:
                        continue
                    if formatted["type"] == "tool_call":
                        print(f"  [TOOL CALL] {formatted['name']}({formatted['arguments']})")
                        tool_trace.append(formatted)
                    elif formatted["type"] == "tool_output":
                        print(f"  [TOOL OUT ] {formatted['name']} -> {formatted['output']}")
                        tool_trace.append(formatted)
                    elif formatted["type"] == "message" and formatted["role"] == "assistant":
                        print(f"AGENT ({elapsed_ms} ms): {formatted['text']}\n")

        # Read final ground-truth rows from SQLite
        from voice_demo_agent.store import connect_db

        conn = connect_db(service.db_path)
        try:
            booking_rows = [dict(r) for r in conn.execute("SELECT * FROM demo_bookings").fetchall()]
            summary_rows = [dict(r) for r in conn.execute("SELECT * FROM sales_summaries").fetchall()]
            consent_rows = [dict(r) for r in conn.execute("SELECT * FROM call_consents").fetchall()]
        finally:
            conn.close()

        report = {
            "model": model,
            "turns": len(caller_turns),
            "turn_latencies_ms": turn_latencies_ms,
            "consent_recorded": bool(consent_rows and consent_rows[0]["consent_granted"] == 1),
            "bookings": booking_rows,
            "sales_summaries": summary_rows,
            "tool_calls_count": sum(1 for t in tool_trace if t["type"] == "tool_call"),
        }
        print("=== CALL SUMMARY REPORT ===")
        print(json.dumps(report, indent=2))

        booked_live = bool(booking_rows and booking_rows[0].get("calendar_event_id"))
        slack_live = bool(summary_rows and summary_rows[0].get("delivered_to_slack") == 1)
        return 0 if (booked_live and slack_live) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_one_live_call()))
