"""SQLite world store initialization and seeding for the Voice Demo-Booking Agent.

Reads ``DEMO_BOOKING_DB_PATH`` (default ``data/demo_booking.sqlite``) so the
Future AGI RL / Simulate harness can point the agent at an isolated per-scenario
database snapshot without modifying agent code.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = PACKAGE_ROOT / "schema.sql"
FAQ_SEED_PATH = PACKAGE_ROOT / "data" / "faq.json"
CALENDAR_SEED_PATH = PACKAGE_ROOT / "data" / "calendar_seed.json"
DEFAULT_DB_PATH = PACKAGE_ROOT / "data" / "demo_booking.sqlite"


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    """Resolve the active SQLite database path from argument or environment."""
    if db_path is not None:
        return Path(db_path)
    raw = os.environ.get("DEMO_BOOKING_DB_PATH", "").strip()
    if not raw:
        return DEFAULT_DB_PATH
    candidate = Path(raw)
    if not candidate.is_absolute():
        return PACKAGE_ROOT / candidate
    return candidate


def connect_db(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys enabled and dict-like rows."""
    target = resolve_db_path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_and_seed_db(
    db_path: str | Path | None = None,
    *,
    faq_path: Path = FAQ_SEED_PATH,
    calendar_path: Path = CALENDAR_SEED_PATH,
) -> Path:
    """Apply ``schema.sql`` and idempotently seed FAQs and calendar slots."""
    target = resolve_db_path(db_path)
    conn = connect_db(target)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))

        faqs: list[dict[str, Any]] = json.loads(faq_path.read_text(encoding="utf-8"))
        for item in faqs:
            conn.execute(
                """
                INSERT OR IGNORE INTO faqs (faq_id, category, question, answer, keywords)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    item["faq_id"],
                    item["category"],
                    item["question"],
                    item["answer"],
                    item.get("keywords", ""),
                ),
            )

        slots: list[dict[str, Any]] = json.loads(
            calendar_path.read_text(encoding="utf-8")
        )
        for slot in slots:
            conn.execute(
                """
                INSERT OR IGNORE INTO calendar_slots (
                    slot_id, start_iso, end_iso, date_str, timezone,
                    host_name, host_email, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    slot["slot_id"],
                    slot["start_iso"],
                    slot["end_iso"],
                    slot["date_str"],
                    slot.get("timezone", "America/Los_Angeles"),
                    slot["host_name"],
                    slot["host_email"],
                    slot.get("status", "available"),
                ),
            )

        conn.commit()
        return target
    finally:
        conn.close()
