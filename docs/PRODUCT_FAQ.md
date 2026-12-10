# Future AGI Product FAQ (Voice Demo-Booking Agent)

This document mirrors [`data/faq.json`](../data/faq.json), which is loaded into the agent's SQLite `faqs` table. Every answer returned by `search_product_faq` is grounded in this source—no real customer data or unverified pricing claims are included.

## Observability & Voice Tracing
- **Voice tracing & turn latency:** OpenTelemetry-native `traceai-livekit` and `traceai-pipecat` capture STT, LLM, TTS, and tool spans with per-turn latency, TTFT, TTFB, token usage, cost, and optional recordings.
- **Turn latency budget:** Agents can enforce a per-turn latency budget (default `1500ms`) and report p50/p95 latency across simulated and live calls.

## Simulation, Evaluations & RL
- **Voice simulation:** Connect a GitHub repo, folder upload, or LiveKit/Vapi/Retell endpoint. Future AGI builds an isolated test world around your agent's tools and runs simulated callers with diverse personas, accents, and interruptions.
- **Evaluations:** 130+ built-in and custom evals (LLM-as-a-judge, Agent-as-a-judge, Jev, Turing audio evals, and deterministic Python checks on the simulated world).
- **Epoch & RL:** Epoch iteratively optimizes failing agents against held-out scenarios. Locked environments also expose an Open Reward Standard RL front door for external trainers.

## Deployment, Security & Gateway
- **Self-hosting:** Apache 2.0 core deployable via Docker Compose (Standalone or Distributed) or Kubernetes Helm (`1.27+`). Enterprise features unlock with an Enterprise license.
- **Security & PII:** Configurable PII scrubbing, `LIVEKIT_TELEMETRY_ALLOW_PII=false`, and Agent Command Center guardrails (PII, prompt injection, leaked secrets).
- **Agent Command Center:** Go-based OpenAI-compatible gateway supporting routing, fallbacks, caching, rate limits, spend budgets, and shadow experiments.

## Pricing & Demo Format
- **Pricing:** Free Cloud starter tier, usage-based Team plans, and custom Enterprise plans (exact enterprise quotes are shared during the live demo—the voice agent must never invent custom discounts or SLA numbers).
- **Demo format:** 30-minute live walkthrough with a solutions engineer tailored to the caller's stack.
- **Assistant scope:** English inbound web/voice demo booking only; outbound campaigns and multi-language booking are out of scope for this assistant.
