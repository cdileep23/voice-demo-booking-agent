"""Future AGI TraceAI Voice Observability (traceai-livekit + traceai-anthropic)
and Pattern #66 turn latency budget tracking.
"""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_TURN_LATENCY_BUDGET_MS = 1500.0


@dataclass
class TracingHandle:
    """Handle returned by :func:`init_futureagi_voice_tracing`."""

    enabled: bool = False
    project_name: str = ""
    tracer_provider: Any = None
    livekit_instrumented: bool = False
    anthropic_instrumented: bool = False

    def flush(self) -> None:
        """Flush buffered OpenTelemetry spans before a LiveKit job exits."""
        provider = self.tracer_provider
        if provider is None:
            return
        force_flush = getattr(provider, "force_flush", None)
        if callable(force_flush):
            try:
                force_flush()
            except Exception as exc:  # noqa: BLE001 - best-effort flush
                logger.warning("TraceAI span flush failed: %s", exc)


def _register_fi_tracer_provider(project_name: str) -> Any:
    """Register Future AGI's OpenTelemetry TracerProvider across SDK layouts."""
    try:
        from fi_instrumentation import register
        from fi_instrumentation.fi_types import ProjectType
    except ImportError:
        from fi_instrumentation.otel import ProjectType, register

    return register(
        project_name=project_name,
        project_type=ProjectType.OBSERVE,
        set_global_tracer_provider=True,
    )


def init_futureagi_voice_tracing(
    *,
    project_name: str | None = None,
) -> TracingHandle:
    """Wire Future AGI TraceAI (`fi-instrumentation-otel`, `traceai-livekit`, `traceai-anthropic`).

    Safe to call inside a LiveKit job ``entrypoint`` (child process). Supports
    both Future AGI Cloud and self-hosted deployments (via ``FI_BASE_URL`` and
    ``FI_TRACES_URL``). Gracefully returns ``TracingHandle(enabled=False)`` when
    ``FI_API_KEY`` / ``FI_SECRET_KEY`` are unset.
    """
    target_project = (
        project_name
        or os.environ.get("FI_PROJECT_NAME", "").strip()
        or "voice-demo-booking-agent"
    )
    api_key = os.environ.get("FI_API_KEY", "").strip()
    secret_key = os.environ.get("FI_SECRET_KEY", "").strip()
    if not api_key or not secret_key:
        logger.info(
            "FI_API_KEY / FI_SECRET_KEY not set; skipping Future AGI TraceAI export."
        )
        return TracingHandle(enabled=False, project_name=target_project)

    try:
        trace_provider = _register_fi_tracer_provider(target_project)
    except Exception as exc:  # noqa: BLE001 - observability must never crash a call
        logger.warning("Failed to initialize Future AGI tracer provider: %s", exc)
        return TracingHandle(enabled=False, project_name=target_project)

    livekit_ok = False
    try:
        import traceai_livekit

        enable_http = getattr(traceai_livekit, "enable_http_attribute_mapping", None)
        instrumentor_cls = getattr(traceai_livekit, "LiveKitInstrumentor", None)
        if callable(enable_http):
            enable_http()
            livekit_ok = True
        if instrumentor_cls is not None:
            instrumentor_cls().instrument(tracer_provider=trace_provider)
            livekit_ok = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("traceai-livekit instrumentation unavailable: %s", exc)

    # Bind LiveKit's own telemetry provider after enabling attribute mapping so
    # LiveKit pipeline spans (STT, VAD, EOU, TTS, room events) export via TraceAI.
    try:
        from livekit.agents.telemetry import set_tracer_provider

        set_tracer_provider(trace_provider)
    except Exception:  # noqa: BLE001
        pass

    anthropic_ok = False
    try:
        from traceai_anthropic import AnthropicInstrumentor

        AnthropicInstrumentor().instrument(tracer_provider=trace_provider)
        anthropic_ok = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("traceai-anthropic instrumentation unavailable: %s", exc)

    logger.info(
        "Future AGI TraceAI enabled (project=%s, livekit=%s, anthropic=%s)",
        target_project,
        livekit_ok,
        anthropic_ok,
    )
    return TracingHandle(
        enabled=True,
        project_name=target_project,
        tracer_provider=trace_provider,
        livekit_instrumented=livekit_ok,
        anthropic_instrumented=anthropic_ok,
    )


def percentile(values: list[float], pct: float) -> float | None:
    """Compute nearest-rank percentile (0..100) over a list of latencies."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil((pct / 100.0) * len(ordered)))
    return round(ordered[min(rank - 1, len(ordered) - 1)], 2)


@dataclass
class TurnLatencySample:
    turn_index: int
    eou_ms: float = 0.0
    llm_ttft_ms: float = 0.0
    tts_ttfb_ms: float = 0.0
    total_ms: float = 0.0
    budget_ms: float = DEFAULT_TURN_LATENCY_BUDGET_MS
    exceeded_budget: bool = False


@dataclass
class TurnLatencyBudgetTracker:
    """Tracks per-turn voice latency (EOU + LLM TTFT + TTS TTFB) against a budget (#66)."""

    budget_ms: float = field(
        default_factory=lambda: float(
            os.environ.get("VOICE_TURN_LATENCY_BUDGET_MS", DEFAULT_TURN_LATENCY_BUDGET_MS)
        )
    )
    samples: list[TurnLatencySample] = field(default_factory=list)
    _pending_eou_ms: float = 0.0
    _pending_llm_ttft_ms: float = 0.0

    def observe_livekit_metric(self, metric: Any) -> TurnLatencySample | None:
        """Consume a LiveKit ``metrics_collected`` metric object.

        Emits a completed :class:`TurnLatencySample` when a TTS TTFB metric
        closes the current voice turn.
        """
        metric_type = getattr(metric, "type", "") or type(metric).__name__.lower()

        if "eou" in metric_type:
            delay_s = float(getattr(metric, "end_of_utterance_delay", 0.0) or 0.0)
            self._pending_eou_ms = max(0.0, delay_s * 1000.0)
            return None

        if "llm" in metric_type:
            ttft_s = float(getattr(metric, "ttft", 0.0) or 0.0)
            self._pending_llm_ttft_ms = max(0.0, ttft_s * 1000.0)
            return None

        if "tts" in metric_type:
            ttfb_s = float(getattr(metric, "ttfb", 0.0) or 0.0)
            return self.record_turn(
                eou_ms=self._pending_eou_ms,
                llm_ttft_ms=self._pending_llm_ttft_ms,
                tts_ttfb_ms=max(0.0, ttfb_s * 1000.0),
            )

        return None

    def record_turn(
        self,
        *,
        eou_ms: float,
        llm_ttft_ms: float,
        tts_ttfb_ms: float,
    ) -> TurnLatencySample:
        """Record one completed voice turn and evaluate it against the latency budget."""
        total = round(eou_ms + llm_ttft_ms + tts_ttfb_ms, 2)
        exceeded = total > self.budget_ms
        sample = TurnLatencySample(
            turn_index=len(self.samples) + 1,
            eou_ms=round(eou_ms, 2),
            llm_ttft_ms=round(llm_ttft_ms, 2),
            tts_ttfb_ms=round(tts_ttfb_ms, 2),
            total_ms=total,
            budget_ms=self.budget_ms,
            exceeded_budget=exceeded,
        )
        self.samples.append(sample)
        self._pending_eou_ms = 0.0
        self._pending_llm_ttft_ms = 0.0

        self._emit_otel_turn_span(sample)
        if exceeded:
            logger.warning(
                "Voice turn %d exceeded latency budget: %.1fms > %.1fms "
                "(eou=%.1fms, llm_ttft=%.1fms, tts_ttfb=%.1fms)",
                sample.turn_index,
                sample.total_ms,
                sample.budget_ms,
                sample.eou_ms,
                sample.llm_ttft_ms,
                sample.tts_ttfb_ms,
            )
        return sample

    def _emit_otel_turn_span(self, sample: TurnLatencySample) -> None:
        """Attach turn latency budget metrics onto the active OTel tracer if available."""
        try:
            from opentelemetry import trace

            tracer = trace.get_tracer("voice_demo_agent.latency_budget")
            with tracer.start_as_current_span("voice.turn.latency_budget") as span:
                span.set_attribute("voice.turn.index", sample.turn_index)
                span.set_attribute("voice.turn.eou_ms", sample.eou_ms)
                span.set_attribute("voice.turn.llm_ttft_ms", sample.llm_ttft_ms)
                span.set_attribute("voice.turn.tts_ttfb_ms", sample.tts_ttfb_ms)
                span.set_attribute("voice.turn.total_ms", sample.total_ms)
                span.set_attribute("voice.turn.budget_ms", sample.budget_ms)
                span.set_attribute("voice.turn.budget_exceeded", sample.exceeded_budget)
        except Exception:  # noqa: BLE001 - best-effort telemetry
            return

    def summary(self) -> dict[str, Any]:
        """Return p50, p95, max, and latency-budget compliance across recorded turns."""
        totals = [s.total_ms for s in self.samples]
        breaches = sum(1 for s in self.samples if s.exceeded_budget)
        p95 = percentile(totals, 95)
        return {
            "turn_count": len(totals),
            "budget_ms": self.budget_ms,
            "p50_ms": percentile(totals, 50),
            "p95_ms": p95,
            "max_ms": round(max(totals), 2) if totals else None,
            "budget_breaches": breaches,
            "within_budget": (p95 <= self.budget_ms) if p95 is not None else True,
        }
