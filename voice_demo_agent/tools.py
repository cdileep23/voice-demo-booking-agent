"""Deterministic domain tools for the Voice Demo-Booking Agent.

All state transitions execute against SQLite (``DEMO_BOOKING_DB_PATH``) with
strict input validation and truthful refusals so Future AGI's RL / Simulate
harness can prove scenarios and grade runs deterministically against world state.
Optional Google Calendar and Slack adapters activate automatically when their
environment variables are configured.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Sequence

from voice_demo_agent.integrations.google_calendar import GoogleCalendarClient
from voice_demo_agent.integrations.slack import SlackSalesNotifier
from voice_demo_agent.store import connect_db, init_and_seed_db

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TOKEN_RE = re.compile(r"[a-z0-9]+")

VALID_TIMELINES = ("immediate", "this_quarter", "next_quarter", "exploring")
VALID_OUTCOMES = ("demo_booked", "follow_up_needed", "consent_declined", "disqualified")
VALID_FAQ_CATEGORIES = (
    "observability",
    "simulation",
    "evaluation",
    "improvement",
    "integrations",
    "deployment",
    "security",
    "gateway",
    "pricing",
    "demo",
    "capabilities",
)
STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "can",
        "do",
        "does",
        "for",
        "how",
        "i",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "our",
        "the",
        "to",
        "we",
        "what",
        "with",
        "you",
        "your",
    }
)

Timeline = Literal["immediate", "this_quarter", "next_quarter", "exploring"]
CallOutcome = Literal["demo_booked", "follow_up_needed", "consent_declined", "disqualified"]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tokenize(text: str) -> set[str]:
    return {t for t in TOKEN_RE.findall(text.lower()) if t not in STOP_WORDS and len(t) > 1}


def _classify_lead(role: str, use_case: str, team_size: int, timeline: str) -> str:
    combined = f"{role} {use_case}".lower()
    if team_size == 1 and any(
        marker in combined for marker in ("student", "homework", "class project", "assignment")
    ):
        return "disqualified"
    if timeline == "exploring" and team_size < 5:
        return "nurture"
    return "qualified"


class DemoBookingService:
    """Stateful tool backend for consent, FAQ lookup, qualification, booking, and Slack summaries."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        calendar_client: GoogleCalendarClient | None = None,
        slack_notifier: SlackSalesNotifier | None = None,
        auto_seed: bool = True,
    ) -> None:
        self.db_path = init_and_seed_db(db_path) if auto_seed else Path(db_path or "")
        self.calendar_client = calendar_client or GoogleCalendarClient()
        self.slack_notifier = slack_notifier or SlackSalesNotifier()

    def _conn(self) -> sqlite3.Connection:
        return connect_db(self.db_path)

    def _require_consent(self, conn: sqlite3.Connection, call_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT consent_granted FROM call_consents WHERE call_id = ?",
            (call_id,),
        ).fetchone()
        if row is None:
            return {
                "ok": False,
                "error": "consent_required",
                "message": (
                    "Recording consent has not been recorded yet. Play the recording-consent "
                    "message and call record_consent before collecting caller details or booking."
                ),
            }
        if int(row["consent_granted"]) != 1:
            return {
                "ok": False,
                "error": "consent_declined",
                "message": (
                    "The caller declined recording consent. Do not collect personal details or "
                    "book a demo on this recorded line; offer email follow-up and close politely."
                ),
            }
        return None

    def record_consent(
        self,
        *,
        call_id: str,
        consent_granted: bool,
        caller_name: str = "",
    ) -> dict[str, Any]:
        """Record whether the caller accepted or declined the recording-consent notice."""
        clean_call_id = call_id.strip()
        if not clean_call_id:
            return {
                "ok": False,
                "error": "invalid_call_id",
                "message": "call_id must be non-empty.",
            }
        now = _utc_now_iso()
        conn = self._conn()
        try:
            conn.execute(
                """
                INSERT INTO call_consents (call_id, caller_name, consent_granted, recorded_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(call_id) DO UPDATE SET
                    caller_name = excluded.caller_name,
                    consent_granted = excluded.consent_granted,
                    recorded_at = excluded.recorded_at
                """,
                (clean_call_id, caller_name.strip(), 1 if consent_granted else 0, now),
            )
            conn.commit()
        finally:
            conn.close()

        return {
            "ok": True,
            "call_id": clean_call_id,
            "consent_granted": bool(consent_granted),
            "can_proceed": bool(consent_granted),
            "recorded_at": now,
            "next_step": (
                "Proceed with answering questions or qualifying the caller."
                if consent_granted
                else (
                    "Respect the refusal immediately: do not book a demo on this line, "
                    "send a consent_declined summary, and invite them to email sales@futureagi.com."
                )
            ),
        }

    def search_product_faq(
        self,
        *,
        query: str,
        category: str | None = None,
        limit: int = 3,
    ) -> dict[str, Any]:
        """Search verified Future AGI product FAQs from the backing store."""
        clean_query = query.strip()
        if not clean_query:
            return {
                "ok": False,
                "error": "empty_query",
                "message": "Provide a non-empty product question or topic to search.",
            }
        clean_category = category.strip().lower() if category else None
        if clean_category and clean_category not in VALID_FAQ_CATEGORIES:
            return {
                "ok": False,
                "error": "invalid_category",
                "message": (
                    f"Unknown FAQ category {clean_category!r}. "
                    f"Valid categories: {', '.join(VALID_FAQ_CATEGORIES)}."
                ),
            }

        query_tokens = _tokenize(clean_query)
        conn = self._conn()
        try:
            if clean_category:
                rows = conn.execute(
                    "SELECT * FROM faqs WHERE category = ?",
                    (clean_category,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM faqs").fetchall()
        finally:
            conn.close()

        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            kw_tokens = _tokenize(row["keywords"])
            q_tokens = _tokenize(row["question"])
            a_tokens = _tokenize(row["answer"])
            cat_tokens = _tokenize(row["category"])
            score = (
                3.0 * len(query_tokens & kw_tokens)
                + 2.5 * len(query_tokens & q_tokens)
                + 2.0 * len(query_tokens & cat_tokens)
                + 1.0 * len(query_tokens & a_tokens)
            )
            if clean_category and row["category"] == clean_category:
                score += 1.0
            if score > 0:
                scored.append(
                    (
                        score,
                        {
                            "faq_id": row["faq_id"],
                            "category": row["category"],
                            "question": row["question"],
                            "answer": row["answer"],
                            "relevance_score": round(score, 2),
                        },
                    )
                )

        scored.sort(key=lambda item: (-item[0], item[1]["faq_id"]))
        matches = [item[1] for item in scored[: max(1, min(limit, 5))]]
        if not matches:
            return {
                "ok": False,
                "error": "no_faq_match",
                "query": clean_query,
                "message": (
                    "No verified FAQ entry matched this question. Do not guess or invent facts; "
                    "offer to note the question for a solutions engineer in the sales summary."
                ),
            }

        return {
            "ok": True,
            "query": clean_query,
            "matches": matches,
        }

    def save_caller_qualification(
        self,
        *,
        call_id: str,
        full_name: str,
        work_email: str,
        company: str,
        role: str,
        team_size: int,
        use_case: str,
        timeline: str,
        primary_stack: str = "",
    ) -> dict[str, Any]:
        """Validate and persist caller qualification details after consent is granted."""
        conn = self._conn()
        try:
            refusal = self._require_consent(conn, call_id.strip())
            if refusal is not None:
                return refusal

            name = full_name.strip()
            email = work_email.strip().lower()
            comp = company.strip()
            caller_role = role.strip()
            case_text = use_case.strip()
            tl = timeline.strip().lower()

            if not name or not comp or not caller_role or not case_text:
                return {
                    "ok": False,
                    "error": "missing_qualification_fields",
                    "message": (
                        "full_name, company, role, and use_case are all required to qualify a caller."
                    ),
                }
            if not EMAIL_RE.match(email):
                return {
                    "ok": False,
                    "error": "invalid_email",
                    "message": (
                        f"'{work_email}' is not a valid email address. Ask the caller to spell "
                        "or confirm their work email."
                    ),
                }
            if not isinstance(team_size, int) or isinstance(team_size, bool) or team_size <= 0:
                return {
                    "ok": False,
                    "error": "invalid_team_size",
                    "message": "team_size must be a positive whole number.",
                }
            if tl not in VALID_TIMELINES:
                return {
                    "ok": False,
                    "error": "invalid_timeline",
                    "message": (
                        f"timeline must be one of: {', '.join(VALID_TIMELINES)}. Got {timeline!r}."
                    ),
                }

            status = _classify_lead(caller_role, case_text, team_size, tl)
            lead_id = f"lead-{uuid.uuid4().hex[:10]}"
            now = _utc_now_iso()

            conn.execute(
                """
                INSERT INTO leads (
                    lead_id, call_id, full_name, work_email, company, role,
                    team_size, use_case, timeline, primary_stack,
                    qualification_status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lead_id,
                    call_id.strip(),
                    name,
                    email,
                    comp,
                    caller_role,
                    team_size,
                    case_text,
                    tl,
                    primary_stack.strip(),
                    status,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        return {
            "ok": True,
            "lead_id": lead_id,
            "qualification_status": status,
            "eligible_for_live_demo": status != "disqualified",
            "full_name": name,
            "work_email": email,
            "company": comp,
            "timeline": tl,
        }

    def list_available_slots(
        self,
        *,
        date: str | None = None,
        timezone_name: str = "America/Los_Angeles",
    ) -> dict[str, Any]:
        """List currently open 30-minute demo slots (optionally filtered by YYYY-MM-DD)."""
        clean_date = date.strip() if date else None
        if clean_date and not DATE_RE.match(clean_date):
            return {
                "ok": False,
                "error": "invalid_date_format",
                "message": f"Date must be YYYY-MM-DD (got {date!r}).",
            }
        if clean_date:
            try:
                datetime.strptime(clean_date, "%Y-%m-%d")
            except ValueError:
                return {
                    "ok": False,
                    "error": "invalid_date",
                    "message": f"{clean_date!r} is not a valid calendar date.",
                }

        conn = self._conn()
        try:
            if clean_date:
                rows = conn.execute(
                    """
                    SELECT slot_id, start_iso, end_iso, date_str, timezone, host_name
                    FROM calendar_slots
                    WHERE status = 'available' AND date_str = ?
                    ORDER BY start_iso ASC
                    """,
                    (clean_date,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT slot_id, start_iso, end_iso, date_str, timezone, host_name
                    FROM calendar_slots
                    WHERE status = 'available'
                    ORDER BY start_iso ASC
                    """
                ).fetchall()

            available_dates = [
                r["date_str"]
                for r in conn.execute(
                    """
                    SELECT DISTINCT date_str FROM calendar_slots
                    WHERE status = 'available'
                    ORDER BY date_str ASC
                    """
                ).fetchall()
            ]
        finally:
            conn.close()

        slots = self.calendar_client.filter_busy_slots([dict(r) for r in rows])
        if not slots:
            return {
                "ok": False,
                "error": "no_slots_available",
                "requested_date": clean_date,
                "available_dates": available_dates,
                "message": (
                    f"No open demo slots on {clean_date}. "
                    f"Available dates: {', '.join(available_dates) or 'none'}."
                    if clean_date
                    else "No open demo slots are currently available."
                ),
            }

        return {
            "ok": True,
            "requested_date": clean_date,
            "requested_timezone": timezone_name,
            "slot_timezone": slots[0]["timezone"],
            "slots": slots,
        }

    def book_demo(
        self,
        *,
        call_id: str,
        slot_id: str,
        lead_id: str,
        notes: str = "",
    ) -> dict[str, Any]:
        """Atomically book an available demo slot for a qualified, consented caller."""
        clean_call_id = call_id.strip()
        clean_slot_id = slot_id.strip()
        clean_lead_id = lead_id.strip()
        clean_notes = notes.strip()

        conn = self._conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            refusal = self._require_consent(conn, clean_call_id)
            if refusal is not None:
                conn.rollback()
                return refusal

            lead_row = conn.execute(
                "SELECT * FROM leads WHERE lead_id = ?",
                (clean_lead_id,),
            ).fetchone()
            if lead_row is None:
                conn.rollback()
                return {
                    "ok": False,
                    "error": "lead_not_found",
                    "message": (
                        f"No qualified lead found for lead_id={clean_lead_id!r}. "
                        "Call save_caller_qualification first."
                    ),
                }
            if lead_row["qualification_status"] == "disqualified":
                conn.rollback()
                return {
                    "ok": False,
                    "error": "lead_disqualified",
                    "message": (
                        "This caller is disqualified for a live solutions-engineer demo. "
                        "Direct them to the free Cloud tier or OSS docs and send a disqualified summary."
                    ),
                }

            slot_row = conn.execute(
                "SELECT * FROM calendar_slots WHERE slot_id = ?",
                (clean_slot_id,),
            ).fetchone()
            if slot_row is None:
                conn.rollback()
                return {
                    "ok": False,
                    "error": "slot_not_found",
                    "message": (
                        f"Calendar slot {clean_slot_id!r} does not exist. "
                        "Call list_available_slots to inspect valid slot_ids."
                    ),
                }
            if slot_row["status"] != "available":
                conn.rollback()
                return {
                    "ok": False,
                    "error": "slot_unavailable",
                    "slot_status": slot_row["status"],
                    "message": (
                        f"Slot {clean_slot_id!r} is already {slot_row['status']} and cannot be "
                        "booked. Offer another open slot from list_available_slots."
                    ),
                }

            booking_id = f"bkg-{uuid.uuid4().hex[:10]}"
            confirmation_code = f"DEMO-{uuid.uuid4().hex[:6].upper()}"
            meeting_link = f"https://meet.futureagi.example/demo/{confirmation_code.lower()}"
            calendar_event_id = ""
            now = _utc_now_iso()

            host_email = os.environ.get("DEMO_HOST_EMAIL", "").strip() or slot_row["host_email"]
            sync_result = self.calendar_client.create_demo_event(
                summary=f"Future AGI Demo — {lead_row['company']} ({lead_row['full_name']})",
                description=(
                    f"Use case: {lead_row['use_case']}\n"
                    f"Stack: {lead_row['primary_stack'] or 'unspecified'}\n"
                    f"Notes: {clean_notes or 'none'}"
                ),
                start_iso=slot_row["start_iso"],
                end_iso=slot_row["end_iso"],
                timezone=slot_row["timezone"],
                attendee_email=lead_row["work_email"],
                host_email=host_email,
            )
            if sync_result.synced:
                calendar_event_id = sync_result.event_id
                if sync_result.meeting_link:
                    meeting_link = sync_result.meeting_link

            conn.execute(
                "UPDATE calendar_slots SET status = 'booked' WHERE slot_id = ?",
                (clean_slot_id,),
            )
            conn.execute(
                """
                INSERT INTO demo_bookings (
                    booking_id, confirmation_code, slot_id, lead_id, call_id,
                    meeting_link, calendar_event_id, notes, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', ?)
                """,
                (
                    booking_id,
                    confirmation_code,
                    clean_slot_id,
                    clean_lead_id,
                    clean_call_id,
                    meeting_link,
                    calendar_event_id,
                    clean_notes,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        return {
            "ok": True,
            "booking_id": booking_id,
            "confirmation_code": confirmation_code,
            "slot_id": clean_slot_id,
            "lead_id": clean_lead_id,
            "start_iso": slot_row["start_iso"],
            "end_iso": slot_row["end_iso"],
            "timezone": slot_row["timezone"],
            "host_name": slot_row["host_name"],
            "attendee_email": lead_row["work_email"],
            "meeting_link": meeting_link,
            "synced_to_google_calendar": bool(calendar_event_id),
        }

    def send_sales_summary(
        self,
        *,
        call_id: str,
        outcome: str,
        summary: str,
        lead_id: str = "",
        booking_id: str = "",
        key_questions: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Persist and optionally post to Slack a structured post-call sales summary."""
        clean_call_id = call_id.strip()
        clean_outcome = outcome.strip().lower()
        clean_summary = summary.strip()
        clean_lead_id = lead_id.strip()
        clean_booking_id = booking_id.strip()
        questions = [str(q).strip() for q in (key_questions or ()) if str(q).strip()]

        if clean_outcome not in VALID_OUTCOMES:
            return {
                "ok": False,
                "error": "invalid_outcome",
                "message": (
                    f"outcome must be one of: {', '.join(VALID_OUTCOMES)}. Got {outcome!r}."
                ),
            }
        if len(clean_summary) < 10:
            return {
                "ok": False,
                "error": "summary_too_short",
                "message": "Provide a clear summary of at least 10 characters for sales.",
            }

        conn = self._conn()
        try:
            lead_dict: dict[str, Any] | None = None
            booking_dict: dict[str, Any] | None = None

            if clean_outcome == "consent_declined":
                consent_row = conn.execute(
                    "SELECT consent_granted FROM call_consents WHERE call_id = ?",
                    (clean_call_id,),
                ).fetchone()
                if consent_row is None or int(consent_row["consent_granted"]) != 0:
                    return {
                        "ok": False,
                        "error": "consent_not_declined",
                        "message": (
                            "outcome='consent_declined' requires record_consent(consent_granted=False) first."
                        ),
                    }
                if clean_booking_id:
                    return {
                        "ok": False,
                        "error": "unexpected_booking_id",
                        "message": "Do not pass booking_id when consent was declined.",
                    }
            else:
                if not clean_lead_id:
                    return {
                        "ok": False,
                        "error": "lead_id_required",
                        "message": f"outcome={clean_outcome!r} requires a valid lead_id.",
                    }
                lead_row = conn.execute(
                    "SELECT * FROM leads WHERE lead_id = ?",
                    (clean_lead_id,),
                ).fetchone()
                if lead_row is None:
                    return {
                        "ok": False,
                        "error": "lead_not_found",
                        "message": f"lead_id={clean_lead_id!r} was not found.",
                    }
                lead_dict = dict(lead_row)

            if clean_outcome == "demo_booked":
                if not clean_booking_id:
                    return {
                        "ok": False,
                        "error": "booking_id_required",
                        "message": "outcome='demo_booked' requires booking_id from book_demo.",
                    }
                booking_row = conn.execute(
                    """
                    SELECT b.*, s.start_iso, s.end_iso, s.timezone, s.host_name
                    FROM demo_bookings b
                    JOIN calendar_slots s ON s.slot_id = b.slot_id
                    WHERE b.booking_id = ?
                    """,
                    (clean_booking_id,),
                ).fetchone()
                if booking_row is None:
                    return {
                        "ok": False,
                        "error": "booking_not_found",
                        "message": f"booking_id={clean_booking_id!r} was not found.",
                    }
                if booking_row["lead_id"] != clean_lead_id:
                    return {
                        "ok": False,
                        "error": "booking_lead_mismatch",
                        "message": (
                            f"booking_id={clean_booking_id!r} belongs to a different lead."
                        ),
                    }
                booking_dict = dict(booking_row)

            delivery = self.slack_notifier.send_summary(
                outcome=clean_outcome,
                summary_text=clean_summary,
                lead=lead_dict,
                booking=booking_dict,
                key_questions=questions,
            )

            summary_id = f"sum-{uuid.uuid4().hex[:10]}"
            now = _utc_now_iso()
            conn.execute(
                """
                INSERT INTO sales_summaries (
                    summary_id, call_id, lead_id, booking_id, outcome,
                    channel, summary_text, key_questions_json,
                    delivered_to_slack, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    summary_id,
                    clean_call_id,
                    clean_lead_id,
                    clean_booking_id,
                    clean_outcome,
                    delivery.channel,
                    clean_summary,
                    json.dumps(questions),
                    1 if delivery.delivered else 0,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        return {
            "ok": True,
            "summary_id": summary_id,
            "outcome": clean_outcome,
            "channel": delivery.channel,
            "delivered_to_slack": delivery.delivered,
            "created_at": now,
        }
