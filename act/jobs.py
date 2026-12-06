"""Jobs: one row per (account, action), safe to request twice, safe to retry.

Lifecycle:
  queued -> running -> succeeded
                    -> retry_wait (transient error, backoff) -> running ...
                    -> waiting_human (CAPTCHA, stage 3)
                    -> failed (permanent error, or out of attempts)
"""
import random
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone


def now_str(delta_s: float = 0) -> str:
    # Same text format as SQLite's datetime('now'), so string comparison == time comparison.
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).strftime("%Y-%m-%d %H:%M:%S")


def create_job(conn: sqlite3.Connection, account_id: int, action: str, request_id: str = "1") -> tuple[sqlite3.Row, bool]:
    """Returns (job, created). The same request twice returns the SAME job, created=False.

    request_id is the business reason for the job (e.g. the member's order id). A NEW
    order is a new job; a retried click on the same order is not.
    """
    key = f"{account_id}:{action}:{request_id}"
    cur = conn.execute(
        "INSERT OR IGNORE INTO jobs (id, idempotency_key, account_id, action, trace_id)"
        " VALUES (?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), key, account_id, action, uuid.uuid4().hex[:16]),
    )
    job = conn.execute("SELECT * FROM jobs WHERE idempotency_key = ?", (key,)).fetchone()
    return job, cur.rowcount == 1


def claim_next(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """Atomically take one runnable job and mark it running (two runners never take the same job)."""
    return conn.execute(
        """
        UPDATE jobs SET status = 'running', attempts = attempts + 1, updated_at = datetime('now')
         WHERE id = (SELECT id FROM jobs
                      WHERE status = 'queued'
                         OR (status = 'retry_wait' AND next_run_at <= datetime('now'))
                      ORDER BY created_at LIMIT 1)
        RETURNING *
        """
    ).fetchone()


def backoff_seconds(attempt: int) -> float:
    # 2 s, 4 s, 8 s ... capped at 60 s, plus jitter so many failed jobs don't retry in lockstep.
    return min(60, 2 ** attempt) + random.uniform(0, 1)


def mark(conn: sqlite3.Connection, job_id: str, status: str, error: str | None = None) -> None:
    conn.execute("UPDATE jobs SET status = ?, last_error = ?, updated_at = datetime('now') WHERE id = ?",
                 (status, error, job_id))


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
