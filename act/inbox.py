"""The alias inbox: verification codes that providers send by signed webhook.

Three rules, each one a line of code below:
  1. VERIFY  - only accept a webhook whose HMAC seal matches and whose timestamp is fresh.
  2. DEDUPE  - the same message_id twice is saved once (providers retry).
  3. CLAIM   - each code is taken by exactly ONE job, in one atomic UPDATE.
"""
import hashlib
import hmac
import os
import sqlite3
import time

from act import db

MAX_SKEW_SECONDS = 300  # reject webhooks older than 5 minutes (replay protection)


class Rejected(Exception):
    """The webhook can't be trusted. The handler answers 401."""


def verify_signature(provider: str, timestamp: str, signature: str, body: bytes,
                     now: float | None = None) -> None:
    secret = os.environ.get(f"WEBHOOK_SECRET_{provider.upper()}")
    if not secret:
        raise Rejected("unknown provider")
    if not timestamp.isdigit():
        raise Rejected("bad timestamp")
    now = time.time() if now is None else now
    if abs(now - int(timestamp)) > MAX_SKEW_SECONDS:
        raise Rejected("stale timestamp")  # a recorded request replayed later fails here
    # Recompute the seal over the EXACT bytes we received, then compare.
    expected = "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body,
                                    hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):  # constant time: no timing leaks
        raise Rejected("bad signature")


def store_code(conn: sqlite3.Connection, message_id: str, provider: str,
               email_alias: str, code: str) -> bool:
    """Save a code. Returns False if this message_id was already saved (a duplicate)."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO verification_codes (message_id, provider, email_alias, code)"
        " VALUES (?, ?, ?, ?)",
        (message_id, provider, email_alias.lower(), code),
    )
    return cur.rowcount == 1  # 1 = inserted, 0 = ignored because the key existed


def claim_code(conn: sqlite3.Connection, job_id: str, email_alias: str, not_before: str) -> str | None:
    """Give the newest unclaimed code for this alias to this job, or None.

    One UPDATE statement = atomic: two jobs can't both get the same code.
    not_before: ignore codes that arrived before this job asked for one (old codes).
    """
    row = conn.execute(
        """
        UPDATE verification_codes
           SET claimed_by_job = ?, claimed_at = datetime('now')
         WHERE message_id = (
                 SELECT message_id FROM verification_codes
                  WHERE email_alias = ? AND claimed_by_job IS NULL AND received_at >= ?
                  ORDER BY received_at DESC LIMIT 1)
           AND claimed_by_job IS NULL
        RETURNING code
        """,
        (job_id, email_alias.lower(), not_before),
    ).fetchone()
    return row["code"] if row else None


def code_for_job(conn: sqlite3.Connection, job_id: str) -> str | None:
    """A code this job already claimed (a retry of the same job reuses it)."""
    row = conn.execute("SELECT code FROM verification_codes WHERE claimed_by_job = ?"
                       " ORDER BY claimed_at DESC LIMIT 1", (job_id,)).fetchone()
    return row["code"] if row else None


def wait_for_code(job_id: str, email_alias: str, not_before: str,
                  timeout_s: float = 60, poll_s: float = 1.0) -> str | None:
    """Poll the inbox until a code arrives or the timeout passes (the job then retries)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with db.open_db() as conn:
            code = claim_code(conn, job_id, email_alias, not_before)
        if code:
            return code
        time.sleep(poll_s)
    return None


def mask(code: str) -> str:
    return code[:2] + "*" * (len(code) - 2)  # never show a full code on a screen or in a log
