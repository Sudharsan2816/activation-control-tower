"""Jobs: one row per (account, action), safe to request twice, safe to retry.

Lifecycle:
  queued -> running -> succeeded
                    -> retry_wait (transient error, backoff) -> running ...
                    -> waiting_human (CAPTCHA, stage 3)
                    -> failed (permanent error, or out of attempts)
"""
import json
import random
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

from act.config import PROVIDERS


def now_str(delta_s: float = 0) -> str:
    # Same text format as SQLite's datetime('now'), so string comparison == time comparison.
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).strftime("%Y-%m-%d %H:%M:%S")


def create_job(conn: sqlite3.Connection, account_id: int, action: str, request_id: str = "1",
               options: dict | None = None) -> tuple[sqlite3.Row, bool]:
    """Returns (job, created). The same request twice returns the SAME job, created=False.

    request_id is the business reason for the job (e.g. the member's order id). A NEW
    order is a new job; a retried click on the same order is not.
    """
    key = f"{account_id}:{action}:{request_id}"
    cur = conn.execute(
        "INSERT OR IGNORE INTO jobs (id, idempotency_key, account_id, action, trace_id, options)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), key, account_id, action, uuid.uuid4().hex[:16], json.dumps(options or {})),
    )
    job = conn.execute("SELECT * FROM jobs WHERE idempotency_key = ?", (key,)).fetchone()
    return job, cur.rowcount == 1


def claim_next(conn: sqlite3.Connection, limits: dict[str, int] | None = None) -> sqlite3.Row | None:
    """Take one runnable job and mark it running, respecting each provider's limit.

    A job that is 'running' OR 'waiting_human' counts against the limit: both hold
    a browser open on that provider. BEGIN IMMEDIATE takes SQLite's write lock first,
    so two runners can't both see "1 free slot" and both take it.
    """
    limits = limits or {name: cfg["max_concurrent"] for name, cfg in PROVIDERS.items()}
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    busy = {r["provider"]: r["n"] for r in conn.execute(
        "SELECT a.provider, COUNT(*) AS n FROM jobs j JOIN provider_accounts a ON a.id = j.account_id"
        " WHERE j.status IN ('running', 'waiting_human') GROUP BY a.provider")}
    candidates = conn.execute(
        "SELECT j.id, a.provider FROM jobs j JOIN provider_accounts a ON a.id = j.account_id"
        " WHERE j.status = 'queued' OR (j.status = 'retry_wait' AND j.next_run_at <= datetime('now'))"
        " ORDER BY j.created_at").fetchall()
    for c in candidates:
        if busy.get(c["provider"], 0) < limits.get(c["provider"], 1):
            return conn.execute(
                "UPDATE jobs SET status = 'running', attempts = attempts + 1, updated_at = datetime('now')"
                " WHERE id = ? RETURNING *", (c["id"],)).fetchone()
    return None  # nothing runnable, or every provider with work is at its limit


def backoff_seconds(attempt: int) -> float:
    # 2 s, 4 s, 8 s ... capped at 60 s, plus jitter so many failed jobs don't retry in lockstep.
    return min(60, 2 ** attempt) + random.uniform(0, 1)


def mark(conn: sqlite3.Connection, job_id: str, status: str, error: str | None = None,
         result: str | None = None) -> None:
    conn.execute("UPDATE jobs SET status = ?, last_error = ?, result = COALESCE(?, result),"
                 " updated_at = datetime('now') WHERE id = ?", (status, error, result, job_id))


def schedule_retry(conn: sqlite3.Connection, job: sqlite3.Row, error: str) -> str:
    """Transient error: wait and retry, or give up when attempts run out. Returns the new status."""
    if job["attempts"] >= job["max_attempts"]:
        mark(conn, job["id"], "failed", f"out of attempts: {error}")
        return "failed"
    conn.execute(
        "UPDATE jobs SET status = 'retry_wait', last_error = ?, next_run_at = ?, updated_at = datetime('now')"
        " WHERE id = ?", (error, now_str(backoff_seconds(job["attempts"])), job["id"]))
    return "retry_wait"


def start_step(conn: sqlite3.Connection, job_id: str, step: str) -> int:
    conn.execute("UPDATE jobs SET current_step = ? WHERE id = ?", (step, job_id))
    return conn.execute("INSERT INTO job_steps (job_id, step, status) VALUES (?, ?, 'running')",
                        (job_id, step)).lastrowid


def finish_step(conn: sqlite3.Connection, step_id: int, status: str, detail: str | None = None,
                screenshot: str | None = None) -> None:
    conn.execute("UPDATE job_steps SET status = ?, detail = ?, screenshot = ?, finished_at = datetime('now')"
                 " WHERE id = ?", (status, detail, screenshot, step_id))
