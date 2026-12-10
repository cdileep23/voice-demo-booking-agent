# Voice Demo-Booking Agent (Future AGI Voice Observability + RL/Simulation Demo)

A real-time **LiveKit Agents** inbound/web voice demo-booking agent built to showcase **Future AGI** voice tracing, turn latency budgets, audio evals, 20-persona voice simulation, Epoch self-improvement, and Open Reward Standard RL testing.

## What This Agent Does

1. **Recording-consent compliance gate:** Immediately plays the recording-consent notice (`RECORDING_CONSENT_GREETING`) and records consent via `record_consent`. If declined, refuses qualification/booking, logs a `consent_declined` summary, and politely offers email follow-up.
2. **Product FAQ grounding (`search_product_faq`):** Answers product questions strictly from `data/faq.json` / SQLite `faqs` table (voice tracing, latency, simulation, evals, Epoch/RL, self-hosting, security/PII, Agent Command Center, pricing, and scope). Refuses truthfully when a topic is uncovered.
3. **Caller qualification (`save_caller_qualification`):** Validates work email, positive team size, and timeline enum (`immediate`, `this_quarter`, `next_quarter`, `exploring`), and classifies leads (`qualified`, `nurture`, `disqualified`).
4. **Calendar availability & atomic demo booking (`list_available_slots`, `book_demo`):** Checks open slots in SQLite (`calendar_slots`), refuses booked/blocked/nonexistent slots atomically, and optionally syncs confirmed demos to **Google Calendar** (`GOOGLE_CALENDAR_ID` + `GOOGLE_CALENDAR_ACCESS_TOKEN`, configurable base URL `GOOGLE_CALENDAR_API_BASE`).
5. **Sales call summary (`send_sales_summary`):** Persists structured post-call summaries to `sales_summaries` and posts to **Slack** when `SLACK_WEBHOOK_URL` is configured.
6. **Voice observability & latency budget (#66 + #67):**
   - Wires `fi-instrumentation-otel` + `traceai-livekit` + `traceai-anthropic` inside LiveKit's job `entrypoint` when `FI_API_KEY` and `FI_SECRET_KEY` are set, and flushes spans on shutdown.
   - Tracks per-turn `EOU + LLM TTFT + TTS TTFB` against `VOICE_TURN_LATENCY_BUDGET_MS` (default `1500 ms`) and emits OpenTelemetry `voice.turn.latency_budget` span attributes so Future AGI Observe reports **p50 / p95 turn latency**.

> **Privacy note:** Zero real customer calls or PII live in this repository. All calendar slots and all 20 caller personas in `personas/caller_personas.json` are synthetic.

---

## Project Layout

```text
voice-demo-booking-agent/
├── agent.py                              # LiveKit Agents entrypoint (Pattern #66 + #67)
├── pyproject.toml                        # Dependencies (livekit-agents, traceai-livekit, etc.)
├── schema.sql                            # Deterministic SQLite world schema
├── .env.example                          # LiveKit, Anthropic, Future AGI, Google Calendar, Slack env vars
├── data/
│   ├── faq.json                          # Verified Future AGI product FAQs
│   └── calendar_seed.json                # Seeded available, booked, and blocked demo slots
├── docs/
│   └── PRODUCT_FAQ.md                    # Human-readable FAQ reference
├── personas/
│   └── caller_personas.json              # 20 synthetic caller personas (accents, interruptions, edge cases)
├── evals/
│   └── report_simulation.py              # Checks >=20 calls, >=85% success rate, p95 turn latency
├── voice_demo_agent/
│   ├── prompts.py                        # Voice-optimized system prompt & consent greeting
│   ├── store.py                          # SQLite init & idempotent seed (`DEMO_BOOKING_DB_PATH`)
│   ├── telemetry.py                      # TraceAI LiveKit setup + TurnLatencyBudgetTracker
│   ├── tools.py                          # Deterministic domain tools & truthful refusals
│   └── integrations/
│       ├── google_calendar.py            # Optional Google Calendar v3 sync adapter
│       └── slack.py                      # Optional Slack webhook sales-summary adapter
└── tests/
    └── test_agent_tools.py               # Offline pytest suite covering all tools, guards & personas
```

---

## Quick Start (Local Development & Live Demo Call)

```bash
cd scratch/voice-demo-booking-agent
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"

# Download Silero VAD weights once
python -m livekit.agents download-files

# Configure keys
cp .env.example .env
# Edit .env with LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET, ANTHROPIC_API_KEY,
# and optionally FI_API_KEY + FI_SECRET_KEY (plus FI_BASE_URL / FI_TRACES_URL if self-hosted).

# Run unit tests (offline, no API keys required)
pytest -q

# Start the LiveKit voice worker (connect via LiveKit Playground / web client)
python agent.py dev
```

---

## Testing in Future AGI's Own RL / Environments

This repo is structured specifically for Future AGI's agent scanner, world builder, voice simulator, Epoch optimizer, and Open Reward Standard RL front door:

- Static framework detection detects `livekit` (`livekit.agents`, `Agent`, `AgentSession`, `WorkerOptions`, `cli`).
- Static dispatch name inference detects `LIVEKIT_AGENT_NAME` default `voice-demo-booking-agent`.
- `schema.sql` + `DEMO_BOOKING_DB_PATH` + deterministic refusals let Future AGI build a clean, isolated test world without touching real Google Calendar or Slack accounts.

### Path 1 — Future AGI UI (Full RL World + 20-Persona Simulation + Epoch + RL Front Door)

1. **Package or push the agent:**
   - Either push `scratch/voice-demo-booking-agent/` to its own GitHub repository, **or** zip the folder to upload directly.
2. **Connect & build the RL environment in Future AGI (`http://localhost:3000` or Cloud):**
   - Open **Simulate / Environments** → **New Environment** → choose **GitHub repository** (or **Upload folder**).
   - Future AGI automatically scans `agent.py`, identifies modality `voice` (`livekit`), reads `SYSTEM_PROMPT`, all 6 `@function_tool` definitions, `schema.sql`, and `data/`.
   - Confirm the contract, let Future AGI build the isolated test world, and generate **20 scenarios** (you can guide the builder using the 20 personas in `personas/caller_personas.json`—covering accents, interruptions, consent refusal, slot conflicts, email typos, and FAQ objections).
3. **Run simulated voice calls & inspect results:**
   - Launch the 20-scenario simulation run.
   - Inspect **Voice Tracing** (per-turn latency breakdown, p95 turn latency, audio playback), **Audio Evals**, and **code-settled sub-goal grading** against the SQLite world state.
   - Verify the acceptance bar: **>= 85% task success across 20 simulated calls** and **p95 turn latency reported**.
4. **Improve with Epoch or connect an external RL trainer:**
   - Click **Debug failures** → **Run Epoch** to automatically search for prompt/config improvements verified on held-out scenarios.
   - To train an external policy via RL: **Lock** the environment version, create a Trainer API key in the RL Access drawer, and point your Open Reward Standard client at Future AGI's RL front door (`/tasks`, `/create_session`, `/create`, `/runs`, `/evaluations`).

### Path 2 — Future AGI UI (Connect Running LiveKit Worker Directly)

1. Start the worker against LiveKit Cloud: `python agent.py start`.
2. In Future AGI UI → **Environments** → **New Environment** → **LiveKit**:
   - **LiveKit server URL:** your `wss://....livekit.cloud` URL
   - **API key & secret:** your LiveKit project credentials
   - **Agent name:** `voice-demo-booking-agent`
   - **System prompt:** paste `SYSTEM_PROMPT` from `voice_demo_agent/prompts.py`
   - **GitHub repo (optional):** link your repo URL so Future AGI reads tools and seeds matching scenarios
   - **Scenario count:** `20`
3. Run preflight and start the 20-call voice simulation.

### Path 3 — Local CLI (`agent-learning-kit` / ALK Harness)

From your `agent-learning-kit` checkout (with Vertex AI / Claude credentials loaded):

```bash
# Autonomous end-to-end build + 20 scenarios + run
agent-learn harness auto \
  --path /Users/dileepkumar/Desktop/monorepo/scratch/voice-demo-booking-agent \
  --count 20

# Or stage-by-stage:
.venv/bin/python -m fi.alk.harness understand --name voice-demo-booking --path /Users/dileepkumar/Desktop/monorepo/scratch/voice-demo-booking-agent
.venv/bin/python -m fi.alk.harness build      --name voice-demo-booking
.venv/bin/python -m fi.alk.harness scenarios  --name voice-demo-booking --count 20
.venv/bin/python -m fi.alk.harness run        --name voice-demo-booking
```

Then verify the acceptance bar from the resulting `runs.json`:

```bash
python evals/report_simulation.py /path/to/runs.json --budget-ms 1500
```
