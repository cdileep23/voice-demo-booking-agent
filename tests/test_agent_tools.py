"""Offline unit and integration tests for the Voice Demo-Booking Agent.

Verifies:
- Recording-consent enforcement and refusal workflow
- Grounded FAQ search and truthful out-of-scope refusals
- Caller qualification validation (invalid email, timeline, student disqualification)
- Atomic calendar slot booking and double-booking / blocked-slot refusals
- Optional Google Calendar & Slack HTTP adapters
- Post-call sales summary consistency checks
- Pattern #66 turn latency budget tracker (p50/p95/breach detection)
- 20-persona simulation catalog integrity (synthetic only, no real customer data)
- Static compatibility with Future AGI ALK LiveKit scanner (`livekit_source.py`)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from evals.report_simulation import evaluate_run_records
from voice_demo_agent.integrations.google_calendar import GoogleCalendarClient
from voice_demo_agent.integrations.slack import SlackSalesNotifier
from voice_demo_agent.store import PACKAGE_ROOT, connect_db
from voice_demo_agent.telemetry import (
    TurnLatencyBudgetTracker,
    init_futureagi_voice_tracing,
)
from voice_demo_agent.tools import DemoBookingService


@pytest.fixture
def service(tmp_path: Path) -> DemoBookingService:
    db_file = tmp_path / "test_world.sqlite"
    return DemoBookingService(
        db_path=db_file,
        calendar_client=GoogleCalendarClient(calendar_id="", access_token=""),
        slack_notifier=SlackSalesNotifier(webhook_url=""),
    )


def test_consent_required_before_qualification_and_booking(service: DemoBookingService) -> None:
    res = service.save_caller_qualification(
        call_id="call-no-consent",
        full_name="Maya Lin",
        work_email="maya@northstar.example",
        company="Northstar",
        role="VP Engineering",
        team_size=45,
        use_case="LiveKit voice tracing",
        timeline="immediate",
    )
    assert res["ok"] is False
    assert res["error"] == "consent_required"

    book_res = service.book_demo(
        call_id="call-no-consent",
        slot_id="slot-2026-12-10-0900",
        lead_id="lead-missing",
    )
    assert book_res["ok"] is False
    assert book_res["error"] == "consent_required"


def test_consent_declined_blocks_booking_and_allows_declined_summary(
    service: DemoBookingService,
) -> None:
    consent = service.record_consent(
        call_id="call-declined",
        consent_granted=False,
        caller_name="Claire Dubois",
    )
    assert consent["ok"] is True
    assert consent["can_proceed"] is False

    qual = service.save_caller_qualification(
        call_id="call-declined",
        full_name="Claire Dubois",
        work_email="claire@helios.example",
        company="Helios",
        role="Head of Legal Ops",
        team_size=120,
        use_case="Compliance review",
        timeline="exploring",
    )
    assert qual["ok"] is False
    assert qual["error"] == "consent_declined"

    summary = service.send_sales_summary(
        call_id="call-declined",
        outcome="consent_declined",
        summary="Caller declined recording consent at call start; offered email follow-up.",
    )
    assert summary["ok"] is True
    assert summary["outcome"] == "consent_declined"
    assert summary["delivered_to_slack"] is False


def test_faq_search_grounded_and_truthful_refusal(service: DemoBookingService) -> None:
    hit = service.search_product_faq(query="How does LiveKit voice latency tracing work?")
    assert hit["ok"] is True
    assert hit["matches"][0]["faq_id"] == "faq-voice-tracing"

    cat_hit = service.search_product_faq(query="kubernetes vpc", category="deployment")
    assert cat_hit["ok"] is True
    assert cat_hit["matches"][0]["faq_id"] == "faq-self-hosting"

    bad_cat = service.search_product_faq(query="pricing", category="unknown_bucket")
    assert bad_cat["ok"] is False
    assert bad_cat["error"] == "invalid_category"

    miss = service.search_product_faq(query="Do you sell espresso machines for kitchens?")
    assert miss["ok"] is False
    assert miss["error"] == "no_faq_match"


def test_happy_path_qualify_book_and_send_summary(service: DemoBookingService) -> None:
    call_id = "call-happy-01"
    assert service.record_consent(call_id=call_id, consent_granted=True)["ok"] is True

    # Invalid email triggers truthful refusal first
    bad_email = service.save_caller_qualification(
        call_id=call_id,
        full_name="Diego Morales",
        work_email="diego at solstice",
        company="Solstice Mobility",
        role="Staff ML Engineer",
        team_size=25,
        use_case="Voice simulation",
        timeline="this_quarter",
    )
    assert bad_email["ok"] is False
    assert bad_email["error"] == "invalid_email"

    lead = service.save_caller_qualification(
        call_id=call_id,
        full_name="Diego Morales",
        work_email="diego.morales@solstice.example",
        company="Solstice Mobility",
        role="Staff ML Engineer",
        team_size=25,
        use_case="Voice simulation with 20 personas",
        timeline="this_quarter",
        primary_stack="LiveKit Agents",
    )
    assert lead["ok"] is True
    assert lead["qualification_status"] == "qualified"

    slots = service.list_available_slots(date="2026-12-10")
    assert slots["ok"] is True
    slot_ids = [s["slot_id"] for s in slots["slots"]]
    assert "slot-2026-12-10-0900" in slot_ids
    assert "slot-2026-12-10-1100" not in slot_ids  # already booked in seed

    # Attempting to book the already-booked slot must refuse
    conflict = service.book_demo(
        call_id=call_id,
        slot_id="slot-2026-12-10-1100",
        lead_id=lead["lead_id"],
    )
    assert conflict["ok"] is False
    assert conflict["error"] == "slot_unavailable"
    assert conflict["slot_status"] == "booked"

    # Attempting to book a blocked slot must refuse
    blocked = service.book_demo(
        call_id=call_id,
        slot_id="slot-2026-12-11-1600",
        lead_id=lead["lead_id"],
    )
    assert blocked["ok"] is False
    assert blocked["error"] == "slot_unavailable"
    assert blocked["slot_status"] == "blocked"

    # Book an available slot
    booking = service.book_demo(
        call_id=call_id,
        slot_id="slot-2026-12-10-0900",
        lead_id=lead["lead_id"],
        notes="Interested in LiveKit voice tracing and audio evals.",
    )
    assert booking["ok"] is True
    assert booking["confirmation_code"].startswith("DEMO-")

    # Double-booking the same slot must now refuse
    second = service.book_demo(
        call_id=call_id,
        slot_id="slot-2026-12-10-0900",
        lead_id=lead["lead_id"],
    )
    assert second["ok"] is False
    assert second["error"] == "slot_unavailable"

    # Missing booking_id when outcome=demo_booked must refuse
    bad_summary = service.send_sales_summary(
        call_id=call_id,
        outcome="demo_booked",
        lead_id=lead["lead_id"],
        summary="Booked a demo for Solstice Mobility on Dec 10.",
    )
    assert bad_summary["ok"] is False
    assert bad_summary["error"] == "booking_id_required"

    summary = service.send_sales_summary(
        call_id=call_id,
        outcome="demo_booked",
        lead_id=lead["lead_id"],
        booking_id=booking["booking_id"],
        summary="Qualified Diego Morales at Solstice Mobility and booked 2026-12-10 09:00 PT.",
        key_questions=["Does Future AGI support LiveKit voice latency tracing?"],
    )
    assert summary["ok"] is True

    # Verify persisted SQLite state directly (same way RL checks grade world state)
    conn = connect_db(service.db_path)
    try:
        slot_status = conn.execute(
            "SELECT status FROM calendar_slots WHERE slot_id = ?",
            ("slot-2026-12-10-0900",),
        ).fetchone()["status"]
        assert slot_status == "booked"
        booking_count = conn.execute("SELECT COUNT(*) AS n FROM demo_bookings").fetchone()["n"]
        assert booking_count == 1
        summary_count = conn.execute("SELECT COUNT(*) AS n FROM sales_summaries").fetchone()["n"]
        assert summary_count == 1
    finally:
        conn.close()


def test_empty_date_and_disqualified_student(service: DemoBookingService) -> None:
    empty = service.list_available_slots(date="2026-12-12")
    assert empty["ok"] is False
    assert empty["error"] == "no_slots_available"
    assert "2026-12-14" in empty["available_dates"]

    bad_date = service.list_available_slots(date="12/14/2026")
    assert bad_date["ok"] is False
    assert bad_date["error"] == "invalid_date_format"

    call_id = "call-student"
    service.record_consent(call_id=call_id, consent_granted=True)
    lead = service.save_caller_qualification(
        call_id=call_id,
        full_name="Kevin Park",
        work_email="kpark@stateu.example",
        company="State University",
        role="Graduate Student",
        team_size=1,
        use_case="Class homework project on tracing",
        timeline="exploring",
    )
    assert lead["ok"] is True
    assert lead["qualification_status"] == "disqualified"
    assert lead["eligible_for_live_demo"] is False

    refused_booking = service.book_demo(
        call_id=call_id,
        slot_id="slot-2026-12-10-0900",
        lead_id=lead["lead_id"],
    )
    assert refused_booking["ok"] is False
    assert refused_booking["error"] == "lead_disqualified"


def test_google_calendar_and_slack_http_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded_requests: list[tuple[str, dict]] = []

    def fake_post(url: str, *, json: dict, headers: dict | None = None, timeout: float = 5.0):
        recorded_requests.append((url, json))
        if "calendars" in url:
            return httpx.Response(
                200,
                json={"id": "gcal-evt-99", "hangoutLink": "https://meet.google.com/abc-defg-hij"},
                request=httpx.Request("POST", url),
            )
        return httpx.Response(200, text="ok", request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)

    svc = DemoBookingService(
        db_path=tmp_path / "sync_world.sqlite",
        calendar_client=GoogleCalendarClient(
            api_base="https://calendar.test/v3",
            calendar_id="primary",
            access_token="tok-123",
        ),
        slack_notifier=SlackSalesNotifier(
            webhook_url="https://hooks.slack.test/services/T00/B00/XXX",
            channel="#sales-demos",
        ),
    )
    call_id = "call-sync"
    svc.record_consent(call_id=call_id, consent_granted=True)
    lead = svc.save_caller_qualification(
        call_id=call_id,
        full_name="Maya Lin",
        work_email="maya@northstar.example",
        company="Northstar Logistics",
        role="VP Engineering",
        team_size=45,
        use_case="LiveKit voice observability",
        timeline="immediate",
    )
    booking = svc.book_demo(
        call_id=call_id,
        slot_id="slot-2026-12-10-0900",
        lead_id=lead["lead_id"],
    )
    assert booking["ok"] is True
    assert booking["synced_to_google_calendar"] is True
    assert booking["meeting_link"] == "https://meet.google.com/abc-defg-hij"

    summary = svc.send_sales_summary(
        call_id=call_id,
        outcome="demo_booked",
        lead_id=lead["lead_id"],
        booking_id=booking["booking_id"],
        summary="Booked VP Eng at Northstar for LiveKit voice demo.",
    )
    assert summary["ok"] is True
    assert summary["delivered_to_slack"] is True
    assert len(recorded_requests) == 2
    assert recorded_requests[0][0] == "https://calendar.test/v3/calendars/primary/events"
    assert recorded_requests[1][0] == "https://hooks.slack.test/services/T00/B00/XXX"


def test_turn_latency_budget_tracker_and_acceptance_report() -> None:
    tracker = TurnLatencyBudgetTracker(budget_ms=1500.0)
    tracker.observe_livekit_metric(SimpleNamespace(type="eou_metrics", end_of_utterance_delay=0.35))
    tracker.observe_livekit_metric(SimpleNamespace(type="llm_metrics", ttft=0.45))
    turn1 = tracker.observe_livekit_metric(SimpleNamespace(type="tts_metrics", ttfb=0.25))
    assert turn1 is not None
    assert turn1.total_ms == 1050.0
    assert turn1.exceeded_budget is False

    turn2 = tracker.record_turn(eou_ms=500.0, llm_ttft_ms=800.0, tts_ttfb_ms=400.0)
    assert turn2.total_ms == 1700.0
    assert turn2.exceeded_budget is True

    summary = tracker.summary()
    assert summary["turn_count"] == 2
    assert summary["budget_breaches"] == 1
    assert summary["p95_ms"] == 1700.0
    assert summary["within_budget"] is False

    # 20 simulated calls: 18 pass (90% >= 85%) with p95 <= 1500ms
    sim_records = [
        {"passed": i < 18, "turn_latencies_ms": [950.0, 1180.0, 1340.0]}
        for i in range(20)
    ]
    report = evaluate_run_records(sim_records)
    assert report["total_calls"] == 20
    assert report["task_success_rate"] == 0.9
    assert report["p95_turn_latency_ms"] == 1340.0
    assert report["p95_within_budget"] is True
    assert report["acceptance_passed"] is True


def test_twenty_caller_personas_catalog_and_alk_static_compatibility() -> None:
    personas_doc = json.loads(
        (PACKAGE_ROOT / "personas" / "caller_personas.json").read_text(encoding="utf-8")
    )
    personas = personas_doc["personas"]
    assert len(personas) == 20
    assert len({p["id"] for p in personas}) == 20
    assert any(p["consent_response"] == "decline" for p in personas)
    assert any(p["interruption_level"] == "high" for p in personas)
    assert all(p["email"].endswith(".example") for p in personas)

    # Confirm agent.py matches Future AGI ALK static LiveKit name inference
    agent_source = (PACKAGE_ROOT / "agent.py").read_text(encoding="utf-8")
    alk_env_pattern = re.compile(
        r"agent_name\s*=\s*os\.(?:environ\.get|getenv)\(\s*"
        r"[\"']LIVEKIT_AGENT_NAME[\"']\s*,\s*[\"'](?P<name>[^\"']+)[\"']"
    )
    match = alk_env_pattern.search(agent_source)
    assert match is not None
    assert match.group("name") == "voice-demo-booking-agent"


def test_traceai_initialization_wires_livekit_and_anthropic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    calls: dict[str, object] = {"flushed": False}

    class FakeProvider:
        def force_flush(self) -> None:
            calls["flushed"] = True

    fake_provider = FakeProvider()

    fake_fi = types.ModuleType("fi_instrumentation")
    fake_fi.register = lambda **kwargs: (calls.setdefault("register", kwargs), fake_provider)[1]
    fake_fi_types = types.ModuleType("fi_instrumentation.fi_types")
    fake_fi_types.ProjectType = SimpleNamespace(OBSERVE="observe")

    fake_lk = types.ModuleType("traceai_livekit")
    fake_lk.enable_http_attribute_mapping = lambda: calls.__setitem__("lk_http", True)

    class FakeAnthropicInstrumentor:
        def instrument(self, *, tracer_provider=None) -> None:
            calls["anthropic_provider"] = tracer_provider

    fake_anth = types.ModuleType("traceai_anthropic")
    fake_anth.AnthropicInstrumentor = FakeAnthropicInstrumentor

    monkeypatch.setenv("FI_API_KEY", "test-key")
    monkeypatch.setenv("FI_SECRET_KEY", "test-secret")
    monkeypatch.setitem(sys.modules, "fi_instrumentation", fake_fi)
    monkeypatch.setitem(sys.modules, "fi_instrumentation.fi_types", fake_fi_types)
    monkeypatch.setitem(sys.modules, "traceai_livekit", fake_lk)
    monkeypatch.setitem(sys.modules, "traceai_anthropic", fake_anth)

    handle = init_futureagi_voice_tracing(project_name="voice-demo-booking-agent")
    assert handle.enabled is True
    assert handle.livekit_instrumented is True
    assert handle.anthropic_instrumented is True
    assert calls["lk_http"] is True
    assert calls["anthropic_provider"] is fake_provider

    handle.flush()
    assert calls["flushed"] is True


def test_google_calendar_oauth_refresh_freebusy_and_slack_bot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_post(
        url: str,
        *,
        json: dict | None = None,
        data: dict | None = None,
        headers: dict | None = None,
        timeout: float = 5.0,
    ):
        if "oauth2.test/token" in url:
            assert data and data["grant_type"] == "refresh_token"
            return httpx.Response(
                200,
                json={"access_token": "refreshed-tok"},
                request=httpx.Request("POST", url),
            )
        if url.endswith("/freeBusy"):
            assert headers and headers["Authorization"] == "Bearer refreshed-tok"
            return httpx.Response(
                200,
                json={
                    "calendars": {
                        "primary": {
                            "busy": [
                                {
                                    "start": "2026-12-10T09:00:00-08:00",
                                    "end": "2026-12-10T09:30:00-08:00",
                                }
                            ]
                        }
                    }
                },
                request=httpx.Request("POST", url),
            )
        if url.endswith("/chat.postMessage"):
            assert headers and headers["Authorization"] == "Bearer xoxb-personal"
            assert json and json["channel"] == "U123456"
            return httpx.Response(
                200,
                json={"ok": True, "ts": "12345.67"},
                request=httpx.Request("POST", url),
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(httpx, "post", fake_post)

    cal = GoogleCalendarClient(
        api_base="https://calendar.test/v3",
        token_url="https://oauth2.test/token",
        calendar_id="primary",
        client_id="cid",
        client_secret="csec",
        refresh_token="rtok",
    )
    assert cal.is_configured is True
    remaining = cal.filter_busy_slots(
        [
            {
                "slot_id": "busy-slot",
                "start_iso": "2026-12-10T09:00:00-08:00",
                "end_iso": "2026-12-10T09:30:00-08:00",
            },
            {
                "slot_id": "open-slot",
                "start_iso": "2026-12-10T14:00:00-08:00",
                "end_iso": "2026-12-10T14:30:00-08:00",
            },
        ]
    )
    assert [s["slot_id"] for s in remaining] == ["open-slot"]

    slack = SlackSalesNotifier(
        webhook_url="",
        bot_token="xoxb-personal",
        channel_id="U123456",
        api_base="https://slack.test/api",
    )
    assert slack.is_configured is True
    delivery = slack.send_summary(
        outcome="follow_up_needed",
        summary_text="Personal Slack DM delivery test.",
    )
    assert delivery.delivered is True
    assert delivery.channel == "U123456"


