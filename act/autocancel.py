"""Cancelling a service the member doesn't use: notice first, the member can keep it, and proof at the end.

  plan()      -> notified --(member presses Keep active)--> kept
                          --(notice ends, still safe)----> cancelling (the normal cancel job)
                                                             -> verifying (a SEPARATE check job)
                                                                  -> cancelled (the provider's page says so)
                                                                  -> failed    (a problem for a person)
                          --(notice ends, no longer safe)-> skipped

The consent side (notice, Keep active, a log) is what Bundled's help centre describes for no-click
cancellations. What this module adds is the execution side: the cancel runs as an ordinary job (retries,
CAPTCHA hand-offs, approved button repairs), and it counts as done only when a second job reads
"cancelled" on the provider's own page. A cancel job that "ran without errors" is not proof.

What decides that a service is unused is NOT here. In the demo the sandbox says so; in production it
would be usage data or a model. Whatever the signal, it can only start a notice. It never cancels.
"""
import sqlite3

from act import care, jobs
from act.config import AUTO_CANCEL_NOTICE_S, PROVIDERS

OPEN = ("notified", "cancelling", "verifying")
FINAL = ("kept", "cancelled", "failed", "skipped")


def name(account) -> str:
    return PROVIDERS[account["provider"]]["name"]


def log(conn: sqlite3.Connection, plan_id: int, text: str, job_id: str | None = None) -> None:
    """The member's activity log: every step is written down, in words they can read."""
    conn.execute("INSERT INTO auto_cancel_events (auto_cancel_id, text, job_id) VALUES (?, ?, ?)", (plan_id, text, job_id))


def latest(conn: sqlite3.Connection, account_id: int) -> sqlite3.Row | None:
    """The newest automatic cancellation of this account, open or finished."""
    return conn.execute("SELECT * FROM auto_cancels WHERE account_id = ? ORDER BY id DESC LIMIT 1", (account_id,)).fetchone()


def why_not(conn: sqlite3.Connection, account: sqlite3.Row) -> str | None:
    """Reasons not to cancel by ourselves. Checked when the notice starts AND again when it ends,
    because a lot can change in between (a payment fails, the member presses Keep active)."""
    if account["status"] != "active":
        return f"the service is {account['status'].replace('_', ' ')}, not active"
    if account["keep_active"]:
        return "the member chose Keep active"
    if care.current(conn, account["id"]):
        return "it has an open problem, so a person decides"
    return None


def plan(conn: sqlite3.Connection, account_id: int, reason: str, source: str,
         notice_s: float | None = None) -> int:
    """Start the notice. Returns the plan's id. Raises ValueError, in plain words, if it may not start."""
    account = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (account_id,)).fetchone()
    if account is None:
        raise ValueError(f"no account with id {account_id}")
    if problem := why_not(conn, account):
        raise ValueError(f"not planned: {problem}")
    if conn.execute("SELECT 1 FROM jobs WHERE account_id = ? AND action = 'cancel'"
                    " AND status NOT IN ('succeeded', 'failed')", (account_id,)).fetchone():
        raise ValueError("not planned: a cancellation is already running")
    cancel_at = jobs.now_str(AUTO_CANCEL_NOTICE_S if notice_s is None else notice_s)
    try:
        plan_id = conn.execute("INSERT INTO auto_cancels (account_id, reason, source, status, cancel_at)"
                               " VALUES (?, ?, ?, 'notified', ?)", (account_id, reason, source, cancel_at)).lastrowid
    except sqlite3.IntegrityError:  # the partial UNIQUE index: one open plan per account
        raise ValueError("not planned: a cancellation is already planned for this service") from None
    log(conn, plan_id, f"Notice sent: we plan to cancel {name(account)} because {reason}. "
                       "Keep active stops it, until the notice ends.")
    return plan_id


def keep(conn: sqlite3.Connection, account_id: int) -> bool:
    """The member presses Keep active. Only a plan still in its notice can be stopped (the WHERE is the guard,
    so a click at the same moment the notice ends can't lose: one UPDATE wins). Returns True if it was stopped."""
    plan_id = conn.execute("UPDATE auto_cancels SET status = 'kept', decided_at = datetime('now')"
                           " WHERE account_id = ? AND status = 'notified' RETURNING id", (account_id,)).fetchone()
    if plan_id is None:
        return False
    account = conn.execute("UPDATE provider_accounts SET keep_active = 1 WHERE id = ? RETURNING provider",
                           (account_id,)).fetchone()
    log(conn, plan_id["id"], f"You chose Keep active. We won't cancel {name(account)} automatically again.")
    return True


def start_due(conn: sqlite3.Connection) -> int:
    """Called by the runner every few seconds. For each notice that has ended: check again that it is still
    safe, then hand it to the ordinary cancel job. Returns how many cancels were started."""
    started = 0
    for p in conn.execute("SELECT * FROM auto_cancels WHERE status = 'notified' AND cancel_at <= datetime('now')").fetchall():
        account = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (p["account_id"],)).fetchone()
        if problem := why_not(conn, account):
            if conn.execute("UPDATE auto_cancels SET status = 'skipped', decided_at = datetime('now')"
                            " WHERE id = ? AND status = 'notified'", (p["id"],)).rowcount:
                log(conn, p["id"], f"Not cancelled: {problem}.")
            continue
        if not conn.execute("UPDATE auto_cancels SET status = 'cancelling' WHERE id = ? AND status = 'notified'",
                            (p["id"],)).rowcount:
            continue  # Keep active won the race
        job, _ = jobs.request(conn, account["id"], "cancel", {"retention": "cancel", "auto_cancel": p["id"]})
        conn.execute("UPDATE auto_cancels SET job_id = ? WHERE id = ?", (job["id"], p["id"]))
        log(conn, p["id"], f"The notice ended. Cancelling with {name(account)} now.", job["id"])
        started += 1
    return started


def after_job(conn: sqlite3.Connection, job, account, outcome: str, result: str | None = None) -> None:
    """Called in the same transaction that finishes a job (after care.after_job). Moves an open plan on."""
    if outcome not in ("succeeded", "failed"):
        return  # it will be retried
    provider, jid = name(account), job["id"]
    if job["action"] == "cancel":
        p = conn.execute("SELECT * FROM auto_cancels WHERE job_id = ? AND status = 'cancelling'", (jid,)).fetchone()
        if p is None:
            return
        if outcome == "succeeded" and result == "cancelled":
            check, _ = jobs.request(conn, account["id"], "check")
            conn.execute("UPDATE auto_cancels SET status = 'verifying', check_job_id = ? WHERE id = ?", (check["id"], p["id"]))
            log(conn, p["id"], f"{provider} accepted the cancellation. Now confirming it in a separate check.", jid)
        else:  # care.after_job has already opened a 'cancel_failed' problem for a person
            _fail(conn, p, "The cancellation did not finish. A person will take over.", jid)
    elif job["action"] == "check":
        p = conn.execute("SELECT * FROM auto_cancels WHERE account_id = ? AND status = 'verifying'", (account["id"],)).fetchone()
        if p is None:
            return
        if outcome == "succeeded" and result == "cancelled":
            conn.execute("UPDATE auto_cancels SET status = 'cancelled', check_job_id = ?, decided_at = datetime('now')"
                         " WHERE id = ?", (jid, p["id"]))
            log(conn, p["id"], f"Checked again: {provider}'s page says the account is cancelled. "
                               "It won't be billed again.", jid)
        elif outcome == "succeeded":  # the provider says it is still live: never report that as cancelled
            text = f"{provider} still shows the account as {result.replace('_', ' ')}. A person will take over."
            care.open_incident(conn, account["id"], "cancel_failed", "robot", "needs_person", text, jid)
            _fail(conn, p, text, jid)
        else:  # the check itself failed: care.after_job has opened a 'check_failed' problem
            _fail(conn, p, f"We could not confirm the cancellation with {provider}. A person will look.", jid)


def _fail(conn: sqlite3.Connection, p, text: str, job_id: str) -> None:
    conn.execute("UPDATE auto_cancels SET status = 'failed', decided_at = datetime('now') WHERE id = ?", (p["id"],))
    log(conn, p["id"], text, job_id)
