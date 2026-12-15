"""Control tower database: what the job runner knows about members, jobs and hand-offs.

Stage 1 only creates the tables. Stages 2-4 fill them.
Create it:  python -m act.db
"""
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(os.environ.get("ACT_DATA_DIR", "data")) / "control_tower.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  full_name  TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- One row per (member, provider): the account Bundled runs for the member.
-- Secrets are NOT here: only the NAMES of vault items.
CREATE TABLE IF NOT EXISTS provider_accounts (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  member_id       INTEGER NOT NULL REFERENCES members(id),
  provider        TEXT NOT NULL,                 -- a key of config.PROVIDERS
  email_alias     TEXT NOT NULL UNIQUE,          -- one alias per account, so each code has one owner
  password_secret TEXT NOT NULL,                 -- vault name, e.g. 'pa/3/password'
  card_secret     TEXT NOT NULL,                 -- vault name, e.g. 'pa/3/card'
  external_id     TEXT,                          -- the provider's account id, once known
  status          TEXT NOT NULL DEFAULT 'none',  -- none | active | payment_failed | cancelled
  keep_active     INTEGER NOT NULL DEFAULT 0,    -- 1 = the member said: never cancel this automatically
  UNIQUE (member_id, provider)
);

-- One job = one (account, action). idempotency_key is UNIQUE, so asking twice
-- for the same thing returns the existing job instead of creating a second one.
CREATE TABLE IF NOT EXISTS jobs (
  id              TEXT PRIMARY KEY,              -- uuid
  idempotency_key TEXT NOT NULL UNIQUE,
  account_id      INTEGER NOT NULL REFERENCES provider_accounts(id),
  action          TEXT NOT NULL,                 -- one of jobs.ACTIONS, checked in create_job
  status          TEXT NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('pending_approval', 'queued', 'running', 'waiting_human', 'retry_wait', 'succeeded', 'failed')),
  current_step    TEXT,                          -- the step to resume from
  attempts        INTEGER NOT NULL DEFAULT 0,
  max_attempts    INTEGER NOT NULL DEFAULT 3,
  next_run_at     TEXT,                          -- when a retry_wait job may run again
  last_error      TEXT,
  trace_id        TEXT NOT NULL,                 -- one id across logs, steps, webhooks
  created_at      TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS jobs_by_status ON jobs (status, next_run_at);

-- The step-by-step trace the dashboard shows.
CREATE TABLE IF NOT EXISTS job_steps (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id      TEXT NOT NULL REFERENCES jobs(id),
  step        TEXT NOT NULL,                     -- 'open_signup', 'submit_signup', 'enter_code', ...
  status      TEXT NOT NULL,                     -- ok | error | waiting_human
  detail      TEXT,
  screenshot  TEXT,                              -- path to a MASKED screenshot
  started_at  TEXT NOT NULL DEFAULT (datetime('now')),
  finished_at TEXT
);

-- The alias inbox. message_id is the PRIMARY KEY, so a re-delivered webhook is a no-op.
-- claimed_by_job is set once, so one code is used by exactly one job.
CREATE TABLE IF NOT EXISTS verification_codes (
  message_id     TEXT PRIMARY KEY,
  provider       TEXT NOT NULL,
  email_alias    TEXT NOT NULL,
  code           TEXT NOT NULL,
  received_at    TEXT NOT NULL DEFAULT (datetime('now')),
  claimed_by_job TEXT REFERENCES jobs(id),
  claimed_at     TEXT
);
CREATE INDEX IF NOT EXISTS codes_unclaimed ON verification_codes (email_alias, claimed_by_job);

-- A person is needed: kind 'captcha' (solve it in the live view) or 'repair' (approve a renamed button).
CREATE TABLE IF NOT EXISTS handoffs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id      TEXT NOT NULL REFERENCES jobs(id),
  kind        TEXT NOT NULL DEFAULT 'captcha',
  step        TEXT NOT NULL,                     -- 'signup' | 'login'
  status      TEXT NOT NULL DEFAULT 'open',      -- open | resolved | rejected | expired
  created_at  TEXT NOT NULL DEFAULT (datetime('now')),
  resolved_at TEXT
);

-- A renamed button on a provider's page: what was proposed, by whom, and the person's answer.
-- approved = 1 rows are the memory: the next job uses them without a model or a person.
CREATE TABLE IF NOT EXISTS repairs (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  handoff_id INTEGER NOT NULL UNIQUE REFERENCES handoffs(id),
  provider   TEXT NOT NULL,
  scripted   TEXT NOT NULL,                      -- the button name in our script
  proposed   TEXT NOT NULL,                      -- the button name on the page now
  goal       TEXT NOT NULL,
  confidence TEXT NOT NULL,
  reason     TEXT NOT NULL,
  source     TEXT NOT NULL,                      -- model id, or the offline matcher
  approved   INTEGER,                            -- NULL = waiting, 1 = yes, 0 = no
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- What the person does in the live view: clicks and typing, applied by the runner in order.
CREATE TABLE IF NOT EXISTS handoff_events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  handoff_id INTEGER NOT NULL REFERENCES handoffs(id),
  kind       TEXT NOT NULL CHECK (kind IN ('click', 'type', 'key')),
  x          REAL,
  y          REAL,
  text       TEXT,
  applied    INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Saved browser login (Playwright storage_state) so cancel/renew skip the login page.
CREATE TABLE IF NOT EXISTS browser_sessions (
  account_id         INTEGER PRIMARY KEY REFERENCES provider_accounts(id),
  storage_state_path TEXT NOT NULL,
  saved_at           TEXT NOT NULL DEFAULT (datetime('now')),
  last_used_at       TEXT
);

-- One row per attempt of a job: was the browser session new or reused, how many walls.
-- This is the denominator for the CAPTCHA RATE (attempts with a wall / all attempts).
CREATE TABLE IF NOT EXISTS job_attempts (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id        TEXT NOT NULL REFERENCES jobs(id),
  provider      TEXT NOT NULL,
  action        TEXT NOT NULL,
  session_kind  TEXT NOT NULL,                   -- 'new' | 'reused'
  captcha_walls INTEGER NOT NULL DEFAULT 0,
  outcome       TEXT,                            -- succeeded | retry_wait | failed
  started_at    TEXT NOT NULL DEFAULT (datetime('now')),
  finished_at   TEXT
);

-- Every CAPTCHA wall seen, for the metrics: rate by provider x step x new/reused session.
CREATE TABLE IF NOT EXISTS captcha_events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id       TEXT NOT NULL REFERENCES jobs(id),
  provider     TEXT NOT NULL,
  step         TEXT NOT NULL,                    -- 'signup' | 'login'
  session_kind TEXT NOT NULL,                    -- 'new' | 'reused'
  seen_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

-- One checkout. The id comes from the order FORM, so a double click is the same order.
CREATE TABLE IF NOT EXISTS orders (
  id         TEXT PRIMARY KEY,
  member_id  INTEGER NOT NULL REFERENCES members(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- A problem with one account, from found to VERIFIED fixed. The rules are in care.py.
CREATE TABLE IF NOT EXISTS incidents (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id  INTEGER NOT NULL REFERENCES provider_accounts(id),
  kind        TEXT NOT NULL,                     -- a key of care.TITLES
  source      TEXT NOT NULL,                     -- 'robot' found it | 'member' told us
  status      TEXT NOT NULL,                     -- checking | fixing | verifying | needs_person | verified | closed
  category    TEXT,                              -- triage label of the member's message
  triaged_by  TEXT,
  auto_fixes  INTEGER NOT NULL DEFAULT 0,        -- the robot replaces a card once per problem, no more
  created_at  TEXT NOT NULL DEFAULT (datetime('now')),
  resolved_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_incident ON incidents (account_id) WHERE status NOT IN ('verified', 'closed');

-- The history of a problem. The member sees these lines too.
CREATE TABLE IF NOT EXISTS incident_events (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  incident_id INTEGER NOT NULL REFERENCES incidents(id),
  text        TEXT NOT NULL,
  job_id      TEXT REFERENCES jobs(id),
  created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Cancelling a service the member doesn't use. The rules are in autocancel.py: a notice first, the member can
-- keep it, and it is 'cancelled' only after a separate check reads that on the provider's page.
CREATE TABLE IF NOT EXISTS auto_cancels (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id   INTEGER NOT NULL REFERENCES provider_accounts(id),
  reason       TEXT NOT NULL,                    -- what the member is told, e.g. 'not used for 45 days'
  source       TEXT NOT NULL,                    -- where the signal came from: 'sandbox' here, usage data in production
  status       TEXT NOT NULL
               CHECK (status IN ('notified', 'kept', 'cancelling', 'verifying', 'cancelled', 'failed', 'skipped')),
  cancel_at    TEXT NOT NULL,                    -- the notice ends here (UTC)
  job_id       TEXT REFERENCES jobs(id),         -- the cancel job
  check_job_id TEXT REFERENCES jobs(id),         -- the separate check that confirms it
  created_at   TEXT NOT NULL DEFAULT (datetime('now')),
  decided_at   TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_auto_cancel ON auto_cancels (account_id)
  WHERE status IN ('notified', 'cancelling', 'verifying');

-- The member's activity log for one automatic cancellation.
CREATE TABLE IF NOT EXISTS auto_cancel_events (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  auto_cancel_id INTEGER NOT NULL REFERENCES auto_cancels(id),
  text           TEXT NOT NULL,
  job_id         TEXT REFERENCES jobs(id),
  created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Faults injected from the admin page (act/admin.py), and what the robot did about each: the admin terminal.
CREATE TABLE IF NOT EXISTS injections (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL,                     -- payment | decline | captcha | rename | unused | switch
  label       TEXT NOT NULL,
  account_id  INTEGER REFERENCES provider_accounts(id),
  job_id      TEXT REFERENCES jobs(id),          -- the cancel job a captcha or rename fault started
  after_id    INTEGER NOT NULL DEFAULT 0,        -- the account's last problem or notice before the fault
  settled     INTEGER NOT NULL DEFAULT 0,
  last_text   TEXT,
  created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS injection_events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  injection_id INTEGER NOT NULL REFERENCES injections(id),
  text         TEXT NOT NULL,
  created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Encrypted secrets, looked up by name (stage 2).
CREATE TABLE IF NOT EXISTS vault_items (
  name       TEXT PRIMARY KEY,
  ciphertext BLOB NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or DB_PATH, timeout=10)  # DB_PATH read at call time (tests swap it)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def open_db(path: Path | None = None):
    conn = connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """Tiny migration: CREATE TABLE IF NOT EXISTS never changes an existing table,
    so new columns are added here (keeps databases from earlier stages working)."""
    columns = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def _update_job_checks(path: Path) -> None:
    """Older databases have CHECK rules on jobs that refuse today's actions and statuses. SQLite can't
    change a CHECK, so rebuild the table the way its docs describe: new table, copy, drop, rename."""
    conn = connect(path)
    try:
        old = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'jobs'").fetchone()["sql"]
        new = old.replace(" CHECK (action IN ('activate', 'cancel'))", "")
        new = new.replace("CHECK (status IN ('queued'", "CHECK (status IN ('pending_approval', 'queued'")
        if new == old:
            return  # already up to date
        new = re.sub(r'CREATE TABLE "?jobs"?', "CREATE TABLE jobs_new", new, count=1)  # quoted after an earlier rebuild
        conn.execute("PRAGMA foreign_keys = OFF")  # other tables point at jobs while it is swapped
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(new)
            conn.execute("INSERT INTO jobs_new SELECT * FROM jobs")
            conn.execute("DROP TABLE jobs")
            conn.execute("ALTER TABLE jobs_new RENAME TO jobs")
            conn.execute("CREATE INDEX jobs_by_status ON jobs (status, next_run_at)")
    finally:
        conn.close()


def init(path: Path | None = None) -> None:
    path = path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with open_db(path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        _add_column_if_missing(conn, "jobs", "options", "TEXT")  # JSON, e.g. {"retention": "cancel"}
        _add_column_if_missing(conn, "jobs", "result", "TEXT")   # final provider status
        _add_column_if_missing(conn, "provider_accounts", "keep_active", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "members", "token", "TEXT")  # the secret part of the member's portal link
        for row in conn.execute("SELECT id FROM members WHERE token IS NULL").fetchall():
            conn.execute("UPDATE members SET token = ? WHERE id = ?", (secrets.token_urlsafe(16), row["id"]))
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS members_token ON members (token)")
    _update_job_checks(path)


if __name__ == "__main__":
    init()
    with open_db() as conn:
        names = [r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    print(f"{DB_PATH}: {', '.join(names)}")
