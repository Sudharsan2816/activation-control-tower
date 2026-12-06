"""Control tower database: what the job runner knows about members, jobs and hand-offs.

Stage 1 only creates the tables. Stages 2-4 fill them.
Create it:  python -m act.db
"""
import os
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
  provider        TEXT NOT NULL,                 -- 'streamly' | 'tunebox'
  email_alias     TEXT NOT NULL UNIQUE,          -- one alias per account, so each code has one owner
  password_secret TEXT NOT NULL,                 -- vault name, e.g. 'pa/3/password'
  card_secret     TEXT NOT NULL,                 -- vault name, e.g. 'pa/3/card'
  external_id     TEXT,                          -- the provider's account id, once known
  status          TEXT NOT NULL DEFAULT 'none',  -- none | active | cancelled
  UNIQUE (member_id, provider)
);

-- One job = one (account, action). idempotency_key is UNIQUE, so asking twice
-- for the same thing returns the existing job instead of creating a second one.
CREATE TABLE IF NOT EXISTS jobs (
  id              TEXT PRIMARY KEY,              -- uuid
  idempotency_key TEXT NOT NULL UNIQUE,
  account_id      INTEGER NOT NULL REFERENCES provider_accounts(id),
  action          TEXT NOT NULL CHECK (action IN ('activate', 'cancel')),
  status          TEXT NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('queued', 'running', 'waiting_human', 'retry_wait', 'succeeded', 'failed')),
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

-- A person is needed (a CAPTCHA wall). The job waits; the person solves it in the live view.
CREATE TABLE IF NOT EXISTS handoffs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id      TEXT NOT NULL REFERENCES jobs(id),
  kind        TEXT NOT NULL DEFAULT 'captcha',
  step        TEXT NOT NULL,                     -- 'signup' | 'login'
  status      TEXT NOT NULL DEFAULT 'open',      -- open | resolved | expired
  created_at  TEXT NOT NULL DEFAULT (datetime('now')),
  resolved_at TEXT
);

-- Saved browser login (Playwright storage_state) so cancel/renew skip the login page.
CREATE TABLE IF NOT EXISTS browser_sessions (
  account_id         INTEGER PRIMARY KEY REFERENCES provider_accounts(id),
  storage_state_path TEXT NOT NULL,
  saved_at           TEXT NOT NULL DEFAULT (datetime('now')),
  last_used_at       TEXT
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


def init(path: Path | None = None) -> None:
    path = path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with open_db(path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)


if __name__ == "__main__":
    init()
    with open_db() as conn:
        names = [r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    print(f"{DB_PATH}: {', '.join(names)}")
