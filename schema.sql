-- Voice Demo-Booking Agent backing schema (SQLite).
-- Used both for local execution and as the deterministic world state in
-- Future AGI RL / Simulate environments.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS call_consents (
    call_id TEXT PRIMARY KEY,
    caller_name TEXT NOT NULL DEFAULT '',
    consent_granted INTEGER NOT NULL CHECK (consent_granted IN (0, 1)),
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS faqs (
    faq_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    keywords TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS leads (
    lead_id TEXT PRIMARY KEY,
    call_id TEXT NOT NULL,
    full_name TEXT NOT NULL,
    work_email TEXT NOT NULL,
    company TEXT NOT NULL,
    role TEXT NOT NULL,
    team_size INTEGER NOT NULL CHECK (team_size > 0),
    use_case TEXT NOT NULL,
    timeline TEXT NOT NULL CHECK (
        timeline IN ('immediate', 'this_quarter', 'next_quarter', 'exploring')
    ),
    primary_stack TEXT NOT NULL DEFAULT '',
    qualification_status TEXT NOT NULL CHECK (
        qualification_status IN ('qualified', 'nurture', 'disqualified')
    ),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calendar_slots (
    slot_id TEXT PRIMARY KEY,
    start_iso TEXT NOT NULL,
    end_iso TEXT NOT NULL,
    date_str TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'America/Los_Angeles',
    host_name TEXT NOT NULL,
    host_email TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('available', 'booked', 'blocked')) DEFAULT 'available'
);

CREATE TABLE IF NOT EXISTS demo_bookings (
    booking_id TEXT PRIMARY KEY,
    confirmation_code TEXT NOT NULL UNIQUE,
    slot_id TEXT NOT NULL UNIQUE REFERENCES calendar_slots(slot_id),
    lead_id TEXT NOT NULL REFERENCES leads(lead_id),
    call_id TEXT NOT NULL,
    meeting_link TEXT NOT NULL,
    calendar_event_id TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('confirmed', 'cancelled')) DEFAULT 'confirmed',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sales_summaries (
    summary_id TEXT PRIMARY KEY,
    call_id TEXT NOT NULL,
    lead_id TEXT NOT NULL DEFAULT '',
    booking_id TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL CHECK (
        outcome IN ('demo_booked', 'follow_up_needed', 'consent_declined', 'disqualified')
    ),
    channel TEXT NOT NULL,
    summary_text TEXT NOT NULL,
    key_questions_json TEXT NOT NULL DEFAULT '[]',
    delivered_to_slack INTEGER NOT NULL CHECK (delivered_to_slack IN (0, 1)) DEFAULT 0,
    created_at TEXT NOT NULL
);
