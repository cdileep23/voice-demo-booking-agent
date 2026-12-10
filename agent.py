"""LiveKit Voice Demo-Booking Agent entrypoint.

Implements:
- Pattern #66: Voice turn with a configurable latency budget (`VOICE_TURN_LATENCY_BUDGET_MS`).
- Pattern #67: Realtime LiveKit room agent (`Agent`, `AgentSession`, `WorkerOptions`, `cli`).
- Future AGI voice observability (`fi-instrumentation-otel` + `traceai-livekit`).
- Recording-consent gate, product FAQ retrieval, caller qualification, calendar
  demo booking (SQLite + optional Google Calendar sync), and Slack sales summaries.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from dotenv import load_dotenv
from livekit.agents import (
    Agent,
    AgentSession,
    JobContext,
    JobProcess,
    RunContext,
    WorkerOptions,
    cli,
    function_tool,
)
from livekit.plugins import anthropic, silero

from voice_demo_agent.prompts import RECORDING_CONSENT_GREETING, SYSTEM_PROMPT
from voice_demo_agent.telemetry import (
    TurnLatencyBudgetTracker,
    init_futureagi_voice_tracing,
)
from voice_demo_agent.tools import CallOutcome, DemoBookingService, Timeline

load_dotenv()

logger = logging.getLogger("voice-demo-booking-agent")
logging.basicConfig(level=logging.INFO)


class VoiceDemoBookingAgent(Agent):
    """Inbound/web voice agent that qualifies callers, answers FAQs, books demos, and notifies sales."""

    def __init__(
        self,
        *,
        call_id: str,
        service: DemoBookingService | None = None,
    ) -> None:
        super().__init__(instructions=SYSTEM_PROMPT)
        self.call_id = call_id
        self.service = service or DemoBookingService()

    @function_tool
    async def record_consent(
        self,
        context: RunContext,
        consent_granted: bool,
        caller_name: str = "",
    ) -> str:
        """Record whether the caller accepted or declined the recording-consent notice.

        Must be called right after the caller responds to the opening consent notice.
        """
        result = self.service.record_consent(
            call_id=self.call_id,
            consent_granted=consent_granted,
            caller_name=caller_name,
        )
        return json.dumps(result)

    @function_tool
    async def search_product_faq(
        self,
        context: RunContext,
        query: str,
        category: str = "",
    ) -> str:
        """Search verified Future AGI product FAQs for tracing, simulation, evals, Epoch, security, pricing, or deployment.

        category is optional; valid values: observability, simulation, evaluation,
        improvement, integrations, deployment, security, gateway, pricing, demo, capabilities.
        """
        result = self.service.search_product_faq(
            query=query,
            category=category or None,
        )
        return json.dumps(result)

    @function_tool
    async def save_caller_qualification(
        self,
        context: RunContext,
        full_name: str,
        work_email: str,
        company: str,
        role: str,
        team_size: int,
        use_case: str,
        timeline: Timeline,
        primary_stack: str = "",
    ) -> str:
        """Validate and save caller qualification details before booking a demo.

        Requires recording consent to be granted first.
        timeline must be one of: immediate, this_quarter, next_quarter, exploring.
        """
        result = self.service.save_caller_qualification(
            call_id=self.call_id,
            full_name=full_name,
            work_email=work_email,
            company=company,
            role=role,
            team_size=team_size,
            use_case=use_case,
            timeline=timeline,
            primary_stack=primary_stack,
        )
        return json.dumps(result)

    @function_tool
    async def list_available_slots(
        self,
        context: RunContext,
        date: str = "",
        timezone: str = "America/Los_Angeles",
    ) -> str:
        """List currently open 30-minute demo slots.

        date is optional and must be YYYY-MM-DD when provided.
        """
        result = self.service.list_available_slots(
            date=date or None,
            timezone_name=timezone,
        )
        return json.dumps(result)

    @function_tool
    async def book_demo(
        self,
        context: RunContext,
        slot_id: str,
        lead_id: str,
        notes: str = "",
    ) -> str:
        """Book an available 30-minute demo slot for a qualified, consented caller.

        Requires record_consent(consent_granted=True) and save_caller_qualification first.
        """
        result = self.service.book_demo(
            call_id=self.call_id,
            slot_id=slot_id,
            lead_id=lead_id,
            notes=notes,
        )
        return json.dumps(result)

    @function_tool
    async def send_sales_summary(
        self,
        context: RunContext,
        outcome: CallOutcome,
        summary: str,
        lead_id: str = "",
        booking_id: str = "",
        key_questions: list[str] | None = None,
    ) -> str:
        """Send a structured post-call summary to sales (persisted to SQLite and Slack if configured).

        outcome must be one of: demo_booked, follow_up_needed, consent_declined, disqualified.
        booking_id is required when outcome is demo_booked.
        """
        result = self.service.send_sales_summary(
            call_id=self.call_id,
            outcome=outcome,
            summary=summary,
            lead_id=lead_id,
            booking_id=booking_id,
            key_questions=key_questions,
        )
        return json.dumps(result)


def prewarm(proc: JobProcess) -> None:
    """Preload Silero VAD once per worker process to minimize first-turn latency (#66)."""
    proc.userdata["vad"] = silero.VAD.load()


async def entrypoint(ctx: JobContext) -> None:
    """LiveKit room job entrypoint for each inbound or web demo call."""
    tracing = init_futureagi_voice_tracing()

    async def _flush_traces() -> None:
        tracing.flush()

    ctx.add_shutdown_callback(_flush_traces)

    call_id = ctx.room.name or f"call-{ctx.job.id}"
    logger.info("Starting VoiceDemoBookingAgent in room=%s", call_id)

    await ctx.connect()

    service = DemoBookingService()
    latency_tracker = TurnLatencyBudgetTracker()
    vad = ctx.proc.userdata.get("vad") or silero.VAD.load()

    stt_model = os.environ.get("LIVEKIT_STT_MODEL", "deepgram/nova-3:en")
    tts_model = os.environ.get(
        "LIVEKIT_TTS_MODEL",
        "cartesia/sonic-3:9626c31c-bec5-4cca-baa8-f8ba9e84c8bc",
    )
    anthropic_model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")

    session = AgentSession(
        stt=stt_model,
        llm=anthropic.LLM(
            model=anthropic_model,
            api_key=os.environ.get("ANTHROPIC_API_KEY"),
            temperature=0.3,
        ),
        tts=tts_model,
        vad=vad,
        allow_interruptions=True,
        min_interruption_duration=0.4,
        min_endpointing_delay=0.45,
    )

    @session.on("metrics_collected")
    def _on_metrics_collected(event: Any) -> None:
        metric = getattr(event, "metrics", event)
        latency_tracker.observe_livekit_metric(metric)

    @session.on("close")
    def _on_session_close(_event: Any) -> None:
        logger.info(
            "Call %s turn latency report: %s",
            call_id,
            json.dumps(latency_tracker.summary()),
        )

    agent = VoiceDemoBookingAgent(call_id=call_id, service=service)
    await session.start(room=ctx.room, agent=agent)

    # Mandatory safety/compliance requirement: play the recording-consent notice first.
    await session.say(RECORDING_CONSENT_GREETING, allow_interruptions=True)


if __name__ == "__main__":
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            prewarm_fnc=prewarm,
            agent_name=os.environ.get("LIVEKIT_AGENT_NAME", "voice-demo-booking-agent"),
        )
    )
