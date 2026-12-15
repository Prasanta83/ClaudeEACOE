-- ITSM ticket database schema (SQLite).
-- Rebuilt from scratch by `python db/build_db.py`.
-- Note: SQLite has no timestamp type; timestamps are ISO-8601 TEXT
-- ("YYYY-MM-DD HH:MM:SS"), which sorts and compares correctly as text.
-- Foreign-key enforcement is per-connection: build_db.py runs PRAGMA foreign_keys=ON.

CREATE TABLE assignment_groups (
    group_id    INTEGER PRIMARY KEY,
    group_name  TEXT NOT NULL UNIQUE
);

CREATE TABLE users (
    user_id     INTEGER PRIMARY KEY,
    full_name   TEXT NOT NULL,
    email       TEXT NOT NULL,          -- Fernet-encrypted at rest (see scripts/crypto_utils.py)
    department  TEXT NOT NULL,
    is_agent    INTEGER NOT NULL DEFAULT 0 CHECK (is_agent IN (0, 1))
                                        -- 1 = support agent who can be assigned tickets
                                        -- 0 = end user who only raises tickets
);

CREATE TABLE incidents (
    incident_id          TEXT PRIMARY KEY,   -- e.g. INC0010001
    short_description    TEXT NOT NULL,
    category             TEXT NOT NULL,
    subcategory          TEXT NOT NULL,
    priority             TEXT NOT NULL CHECK (priority IN
                            ('1 - Critical', '2 - High', '3 - Moderate', '4 - Low')),
    impact               TEXT NOT NULL CHECK (impact  IN ('High', 'Medium', 'Low')),
    urgency              TEXT NOT NULL CHECK (urgency IN ('High', 'Medium', 'Low')),
    status               TEXT NOT NULL CHECK (status IN
                            ('New', 'In Progress', 'On Hold', 'Resolved', 'Closed', 'Cancelled')),
    assignment_group_id  INTEGER NOT NULL REFERENCES assignment_groups(group_id),
    assigned_to_id       INTEGER REFERENCES users(user_id),   -- NULL = not yet picked up
    caller_id            INTEGER NOT NULL REFERENCES users(user_id),
    opened_at            TEXT NOT NULL,
    resolved_at          TEXT,                                -- NULL until resolved
    closed_at            TEXT,                                -- NULL until closed/cancelled
    sla_target_hours     INTEGER NOT NULL,
    sla_breached         INTEGER NOT NULL CHECK (sla_breached IN (0, 1)),  -- precomputed
    reopen_count         INTEGER NOT NULL DEFAULT 0 CHECK (reopen_count >= 0)
);

CREATE INDEX idx_incidents_group    ON incidents(assignment_group_id);
CREATE INDEX idx_incidents_assignee ON incidents(assigned_to_id);
CREATE INDEX idx_incidents_caller   ON incidents(caller_id);
CREATE INDEX idx_incidents_status   ON incidents(status);
CREATE INDEX idx_incidents_priority ON incidents(priority);
CREATE INDEX idx_incidents_opened   ON incidents(opened_at);
