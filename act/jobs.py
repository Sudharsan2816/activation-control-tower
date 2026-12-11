"""Jobs: one row per (account, action), safe to request twice, safe to retry.

Lifecycle:
  pending_approval -> queued   (only for jobs an AI client asked for: a person approves first)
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

ACTIONS = ("activate", "cancel", "check", "fix_payment")


def now_str(delta_s: float = 0) -> str:
    # Same text format as SQLite's datetime('now'), so string comparison == time comparison.
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).strftime("%Y-%m-%d %H:%M:%S")


def create_job(conn: sqlite3.Connection, account_id: int, action: str, request_id: str = "1",
               options: dict | None = None, status: str = "queued") -> tuple[sqlite3.Row, bool]:
    """Returns (job, created). The same request twice returns the SAME job, created=False.

    request_id is the business reason for the job (e.g. the member's order id). A NEW
    order is a new job; a retried click on the same order is not.
    status is where a NEW job starts: 'queued', or 'pending_approval' if a person must say yes first.
    """
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    if status not in ("queued", "pending_approval"):  # INSERT OR IGNORE would hide a bad status, so check here
        raise ValueError(f"a job can't start as {status!r}")
    key = f"{account_id}:{action}:{request_id}"
    cur = conn.execute(
        "INSERT OR IGNORE INTO jobs (id, idempotency_key, account_id, action, trace_id, options, status)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), key, account_id, action, uuid.uuid4().hex[:16], json.dumps(options or {}), status),
    )
    job = conn.execute("SELECT * FROM jobs WHERE idempotency_key = ?", (key,)).fetchone()
    return job, cur.rowcount == 1


def request(conn: sqlite3.Connection, account_id: int, action: str,
            options: dict | None = None, status: str = "queued") -> tuple[sqlite3.Row, bool]:
    """For actions that may happen many times (check, fix, cancel after a failure): returns the one
    already waiting or running, else creates the next. So a double click is still one job."""
    waiting = conn.execute("SELECT * FROM jobs WHERE account_id = ? AND action = ?"
                           " AND status NOT IN ('succeeded', 'failed')", (account_id, action)).fetchone()
    if waiting:
        return waiting, False
    done = conn.execute("SELECT COUNT(*) FROM jobs WHERE account_id = ? AND action = ?",
                        (account_id, action)).fetchone()[0]
    return create_job(conn, account_id, action, f"n{done + 1}", options, status)


def approve(conn: sqlite3.Connection, job_id: str, by: str) -> None:
    """A person says yes: pending_approval -> queued, with who and when in job_steps.
    The WHERE clause is the guard: only a waiting job changes, and only the first approval counts."""
    cur = conn.execute("UPDATE jobs SET status = 'queued', updated_at = datetime('now')"
                       " WHERE id = ? AND status = 'pending_approval'", (job_id,))
    if cur.rowcount == 0:
        job = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        raise ValueError(f"job is '{job['status']}', only 'pending_approval' can be approved" if job
                         else f"no job with id {job_id}")
    conn.execute("INSERT INTO job_steps (job_id, step, status, detail, finished_at)"
                 " VALUES (?, 'approved', 'ok', ?, datetime('now'))", (job_id, f"approved by {by}"))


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
        " WHERE (j.status = 'queued' OR (j.status = 'retry_wait' AND j.next_run_at <= datetime('now')))"
        # One job at a time per account: a check must not read the page while a cancel is changing it.
        " AND NOT EXISTS (SELECT 1 FROM jobs k WHERE k.account_id = j.account_id"
        "                  AND k.status IN ('running', 'waiting_human'))"
        # What members are waiting for goes before the routine checks.
        " ORDER BY COALESCE(json_extract(j.options, '$.auto'), 0), j.created_at, j.rowid").fetchall()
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
