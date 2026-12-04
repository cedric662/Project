-- CLA Task Hub database (SQLite). Owner of each table is in the comment.

DROP TABLE IF EXISTS meetings;
DROP TABLE IF EXISTS reminder_log;
DROP TABLE IF EXISTS board_columns;
DROP TABLE IF EXISTS ms_accounts;
DROP TABLE IF EXISTS notifications;
DROP TABLE IF EXISTS check_ins;
DROP TABLE IF EXISTS priority_overrides;
DROP TABLE IF EXISTS milestones;
DROP TABLE IF EXISTS handovers;
DROP TABLE IF EXISTS task_comments;
DROP TABLE IF EXISTS task_history;
DROP TABLE IF EXISTS task_suggestions;
DROP TABLE IF EXISTS tasks;
DROP TABLE IF EXISTS redaction_map;
DROP TABLE IF EXISTS redaction_rules;
DROP TABLE IF EXISTS message_sources;
DROP TABLE IF EXISTS engagement_members;
DROP TABLE IF EXISTS engagements;
DROP TABLE IF EXISTS users;

-- Member 1 -------------------------------------------------------------
CREATE TABLE users (
    user_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN
                  ('director','associate_director','manager','senior_associate','associate','intern','admin')),
    is_active     INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Member 4 -------------------------------------------------------------
CREATE TABLE engagements (
    engagement_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    code           TEXT NOT NULL UNIQUE,
    client_name    TEXT NOT NULL,
    service_line   TEXT NOT NULL CHECK (service_line IN ('assurance','tax','valuation','risk','other')),
    financial_year TEXT,
    manager_id     INTEGER REFERENCES users(user_id),
    start_date     TEXT,
    end_date       TEXT,
    check_in_days  INTEGER NOT NULL DEFAULT 2 CHECK (check_in_days BETWEEN 1 AND 14),
    status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed'))
);

CREATE TABLE engagement_members (
    engagement_id INTEGER NOT NULL REFERENCES engagements(engagement_id) ON DELETE CASCADE,
    user_id       INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    PRIMARY KEY (engagement_id, user_id)
);

-- Member 1 -------------------------------------------------------------
-- The AI only ever gets redacted_body. The real text (original_body) is kept for the people on the email
-- to read in their Inbox, and is deleted after ORIGINAL_RETENTION_DAYS (7).
CREATE TABLE message_sources (
    source_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    engagement_id INTEGER REFERENCES engagements(engagement_id),
    channel       TEXT NOT NULL CHECK (channel IN ('outlook','teams','note','pdf')),
    sender        TEXT,
    recipients    TEXT,
    sent_at       TEXT,
    subject       TEXT,
    redacted_body TEXT NOT NULL,         -- what the AI step sees
    original_body TEXT,                  -- the real text, shown only to the people the email is from / to.
                                         -- Never sent to the AI. Cleared after ORIGINAL_RETENTION_DAYS.
    mask_counts   TEXT,                 -- e.g. "PERSON:2, AMOUNT:1" (counts only, for the audit trail)
    message_id    TEXT UNIQUE,          -- stops the same email being imported twice
    thread_key    TEXT,                 -- same key = same conversation
    status        TEXT NOT NULL DEFAULT 'processed'
                  CHECK (status IN ('processed','fyi','blocked','failed')),
    status_reason TEXT,
    held          INTEGER NOT NULL DEFAULT 0, -- 1 = Inbox only: an untagged email, NOT sent to the AI
    mailbox_owner INTEGER REFERENCES users(user_id), -- whose Outlook it came from (the Power Automate file owner)
    imported_by   INTEGER REFERENCES users(user_id),
    imported_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE redaction_rules (
    rule_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    term       TEXT NOT NULL UNIQUE,
    label      TEXT NOT NULL CHECK (label IN ('CLIENT','PROJECT','PERSON','OTHER')),
    created_by INTEGER REFERENCES users(user_id),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE redaction_map (
    map_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id      INTEGER NOT NULL REFERENCES message_sources(source_id) ON DELETE CASCADE,
    token          TEXT NOT NULL,
    original_value TEXT NOT NULL
);

-- Member 3: extra lists a manager adds to the board ----------------------
-- Each custom list sits next to one built-in status (base_status). A card in it
-- still has that status, so every rule (review gate, only managers close) still applies.
CREATE TABLE board_columns (
    column_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    base_status TEXT NOT NULL CHECK (base_status IN
                ('todo','in_progress','pending_clarification','with_client','with_reviewer','done')),
    position    INTEGER NOT NULL DEFAULT 0,
    created_by  INTEGER REFERENCES users(user_id),
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Shared: created by Member 1, reviewed by Member 2, moved by Member 3 --
CREATE TABLE tasks (
    task_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id      INTEGER REFERENCES message_sources(source_id),
    engagement_id  INTEGER REFERENCES engagements(engagement_id),
    action         TEXT NOT NULL,
    owner_id       INTEGER REFERENCES users(user_id),   -- who is responsible
    holder_id      INTEGER REFERENCES users(user_id),   -- who has it right now
    requested_by   TEXT,
    due_date       TEXT,
    effort_hours   REAL NOT NULL DEFAULT 2,
    manager_rank   INTEGER CHECK (manager_rank BETWEEN 1 AND 5),
    status         TEXT NOT NULL DEFAULT 'suggested' CHECK (status IN
                   ('suggested','dismissed','todo','in_progress','pending_clarification',
                    'with_client','with_reviewer','done')),
    confidence     REAL,
    flags          TEXT,              -- comma separated: no_owner,no_due_date,vague_action
    evidence_quote TEXT,
    review_link    TEXT,
    calendar_event_id TEXT,
    column_id      INTEGER REFERENCES board_columns(column_id) ON DELETE SET NULL,  -- custom board list (Member 3)
    checkin_requested_at TEXT,        -- a manager asked for an update now (Member 3)           -- Outlook Calendar event for the deadline (Member 3)
    last_chased_at TEXT,
    confirmed_by   INTEGER REFERENCES users(user_id),
    confirmed_at   TEXT,
    dismiss_reason TEXT,
    completed_at   TEXT,
    created_by     INTEGER REFERENCES users(user_id),
    created_at     TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_tasks_status_due ON tasks(status, due_date);

-- Member 2 -------------------------------------------------------------
CREATE TABLE task_suggestions (      -- "this follow-up email changes an existing task"
    suggestion_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id       INTEGER NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    source_id     INTEGER REFERENCES message_sources(source_id) ON DELETE SET NULL,
    field         TEXT NOT NULL CHECK (field IN ('due_date','status','chased')),
    new_value     TEXT NOT NULL,
    reason        TEXT,
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','accepted','dismissed')),
    decided_by    INTEGER REFERENCES users(user_id),
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE task_history (          -- audit trail: who changed what, when
    history_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    user_id    INTEGER REFERENCES users(user_id),
    field      TEXT NOT NULL,
    old_value  TEXT,
    new_value  TEXT,
    changed_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE task_comments (
    comment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES users(user_id),
    body       TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    edited_at  TEXT
);

CREATE TABLE handovers (
    handover_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id      INTEGER NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    from_user_id INTEGER NOT NULL REFERENCES users(user_id),
    to_user_id   INTEGER NOT NULL REFERENCES users(user_id),
    reason       TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending','accepted','rejected','cancelled')),
    requested_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    decided_at   TEXT
);

-- Member 3 -------------------------------------------------------------
CREATE TABLE milestones (
    milestone_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id      INTEGER NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    title        TEXT NOT NULL,
    due_date     TEXT NOT NULL,
    done_at      TEXT
);

CREATE TABLE priority_overrides (    -- every manual re-rank needs a reason
    override_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     INTEGER NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(user_id),
    old_rank    INTEGER,
    new_rank    INTEGER,
    reason      TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE check_ins (
    checkin_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     INTEGER NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(user_id),
    answer      TEXT NOT NULL CHECK (answer IN ('on_track','blocked','with_client','ready_for_review')),
    note        TEXT,
    answered_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE notifications (
    notification_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    message         TEXT NOT NULL,
    link            TEXT,
    is_read         INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Member 1: one row per user who connected their Microsoft 365 account -------------
CREATE TABLE ms_accounts (
    user_id         INTEGER PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
    account_email   TEXT NOT NULL,
    token_cache     TEXT NOT NULL,      -- Microsoft login tokens (sensitive: never show or export)
    mail_folder_id  TEXT,               -- the Outlook folder Sync reads
    mail_delta_link TEXT,               -- bookmark so the next sync only gets NEW mail
    teams_since     TEXT,               -- newest Teams message already imported
    connected_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Member 3: remembers which reminders were already sent, so nobody gets the same one twice a day
CREATE TABLE reminder_log (
    task_id INTEGER NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    kind    TEXT NOT NULL,              -- due_tomorrow, due_today, overdue, checkin
    day     TEXT NOT NULL,
    PRIMARY KEY (task_id, kind, day)
);

-- Member 3: meeting rooms (Outlook Calendar via Power Automate, or made by hand) -----------------
CREATE TABLE meetings (
    meeting_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id   TEXT UNIQUE,                    -- Outlook event id; NULL for rooms made by hand
    subject       TEXT NOT NULL,
    start_at      TEXT NOT NULL,                  -- local time, YYYY-MM-DD HH:MM:SS
    end_at        TEXT,
    location      TEXT,
    join_url      TEXT,                           -- Teams / Zoom link
    organizer     TEXT,
    attendees     TEXT,
    engagement_id INTEGER REFERENCES engagements(engagement_id) ON DELETE SET NULL,
    agenda        TEXT,
    source        TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','outlook')),
    cancelled     INTEGER NOT NULL DEFAULT 0,
    created_by    INTEGER REFERENCES users(user_id),
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at    TEXT
);
CREATE INDEX idx_meetings_start ON meetings(start_at);
