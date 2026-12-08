"""SQLite storage for ONE fake provider. Each provider gets its own file."""
import hashlib
import hmac
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,            -- 'captcha_signup' | 'captcha_login' | 'redesign' | 'decline_cards'
  value TEXT NOT NULL                -- '0' or '1'
);

CREATE TABLE IF NOT EXISTS accounts (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  email         TEXT NOT NULL UNIQUE,      -- UNIQUE: the provider refuses a second account
  password_hash TEXT NOT NULL,
  status        TEXT NOT NULL,             -- pending_verification | needs_plan | needs_payment | active | payment_failed | cancelled
  plan          TEXT,
  card_last4    TEXT,                      -- we NEVER store the full card number
  payment_ref   TEXT,                      -- partner API: a payment token instead of a card
  verify_code   TEXT,
  discount      TEXT,                      -- set when a retention offer is accepted
  created_via   TEXT NOT NULL,             -- browser | partner_api
  created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- One row per browser (the 'sid' cookie). A reused browser session keeps its row.
CREATE TABLE IF NOT EXISTS web_sessions (
  sid            TEXT PRIMARY KEY,
  account_id     INTEGER REFERENCES accounts(id),   -- NULL = logged out
  captcha_passed INTEGER NOT NULL DEFAULT 0,        -- 1 = a human solved the wall; used up by the next signup/login
  created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS captchas (
  id     TEXT PRIMARY KEY,
  sid    TEXT NOT NULL,              -- a challenge belongs to one browser session
  answer TEXT NOT NULL,
  used   INTEGER NOT NULL DEFAULT 0  -- one try per image
);

-- Transactional outbox: the email row is saved in the same transaction as the
-- account, and delivered AFTER commit. If delivery fails, the row stays and can
-- be re-sent; nothing is lost.
CREATE TABLE IF NOT EXISTS outbox (
  id         TEXT PRIMARY KEY,       -- message id, sent as X-Message-Id
  to_email   TEXT NOT NULL,
  code       TEXT NOT NULL,
  delivered  INTEGER NOT NULL DEFAULT 0,
  attempts   INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Partner API idempotency: one row per Idempotency-Key, with the saved answer.
CREATE TABLE IF NOT EXISTS partner_requests (
  idempotency_key TEXT PRIMARY KEY,
  request_hash    TEXT NOT NULL,     -- same key + different body = client bug -> 422
  status_code     INTEGER,
  response_json   TEXT,
  created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10)   # wait up to 10 s for another writer
    conn.row_factory = sqlite3.Row             # rows behave like dicts: row["email"]
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def open_db(path: Path):
    """One transaction: commit if the block finishes, roll back if it raises."""
    conn = connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open_db(path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")  # readers don't block the writer
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT OR IGNORE INTO settings VALUES ('captcha_signup', '0'), ('captcha_login', '0'),"
            " ('redesign', '0'), ('decline_cards', '0')"
        )


def get_setting(conn: sqlite3.Connection, key: str) -> bool:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row is not None and row["value"] == "1"


def set_setting(conn: sqlite3.Connection, key: str, on: bool) -> None:
    conn.execute("UPDATE settings SET value = ? WHERE key = ?", ("1" if on else "0", key))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100_000)
    return salt.hex() + "$" + digest.hex()


def check_password(password: str, stored: str) -> bool:
    salt_hex, digest_hex = stored.split("$")
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 100_000)
    return hmac.compare_digest(digest.hex(), digest_hex)  # constant-time compare
