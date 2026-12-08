"""Problems with a member's service: who noticed, what the robot did, and when it was REALLY fixed.

The one rule: a problem becomes 'verified' only when a separate check job has read the provider's own
status and it is right. A repair that "ran without errors" is not proof, so it only leads to a check.

  found (daily check, a member's message, or a failed job)
    -> checking  -> fixing -> verifying -> verified
                 -> needs_person            -> closed (by a person, with a note; never shown as verified)

What the robot may do alone: read a status, and replace a card the provider refused, ONCE per problem.
Everything else (a second card, an account that vanished, a complaint we can't reproduce) goes to a person.
"""
import sqlite3

from act import jobs
from act.config import CHECK_EVERY_S, PROVIDERS

DONE = ("verified", "closed")
TITLES = {"payment_failed": "Payment failed", "reported": "Reported by the member",
          "access_lost": "Account no longer active", "check_failed": "Could not check the account",
          "activate_failed": "Setup did not finish", "cancel_failed": "Cancellation did not finish"}


def name(account) -> str:
    return PROVIDERS[account["provider"]]["name"]


def current(conn: sqlite3.Connection, account_id: int):
    return conn.execute("SELECT * FROM incidents WHERE account_id = ? AND status NOT IN ('verified', 'closed')",
                        (account_id,)).fetchone()


def note(conn, incident_id: int, text: str, job_id: str | None = None) -> None:
    conn.execute("INSERT INTO incident_events (incident_id, text, job_id) VALUES (?, ?, ?)", (incident_id, text, job_id))


def move(conn, incident_id: int, status: str, text: str, job_id: str | None = None) -> None:
    conn.execute("UPDATE incidents SET status = ?, resolved_at = CASE WHEN ? IN ('verified', 'closed')"
                 " THEN datetime('now') END WHERE id = ?", (status, status, incident_id))
    note(conn, incident_id, text, job_id)


def open_incident(conn, account_id: int, kind: str, source: str, status: str, text: str,
                  job_id: str | None = None) -> tuple[int, bool]:
    """One open problem per account (a UNIQUE index): a second report joins the first. Returns (id, is_new)."""
    cur = conn.execute("INSERT OR IGNORE INTO incidents (account_id, kind, source, status) VALUES (?, ?, ?, ?)",
                       (account_id, kind, source, status))
    incident_id = current(conn, account_id)["id"]
    note(conn, incident_id, text, job_id)
    return incident_id, cur.rowcount == 1


def report(conn, account, message: str, category: str, triaged_by: str) -> int:
    """A member says something is wrong. Whatever they wrote, the first step is to look at the provider."""
    incident_id, _ = open_incident(conn, account["id"], "reported", "member", "checking", f"Member wrote: “{message}”")
    conn.execute("UPDATE incidents SET category = ?, triaged_by = ? WHERE id = ?", (category, triaged_by, incident_id))
    jobs.request(conn, account["id"], "check")
    note(conn, incident_id, f"Checking the account with {name(account)} now.")
    return incident_id


def schedule_checks(conn, every_s: int = CHECK_EVERY_S) -> int:
    """Queue a check for every live account not looked at for every_s seconds.
    Accounts with an open problem are skipped: that problem has its own next step."""
    due = conn.execute("""
        SELECT a.id FROM provider_accounts a
         WHERE a.status = 'active'
           AND NOT EXISTS (SELECT 1 FROM incidents i WHERE i.account_id = a.id AND i.status NOT IN ('verified', 'closed'))
           AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.account_id = a.id
                            AND (j.status NOT IN ('succeeded', 'failed') OR j.updated_at > datetime('now', ?)))""",
                       (f"-{int(every_s)} seconds",)).fetchall()
    for row in due:
        jobs.request(conn, row["id"], "check", {"auto": True})
    return len(due)


def after_job(conn, job, account, outcome: str, result: str | None = None, error: str | None = None) -> None:
    """Called in the same transaction that finishes a job. Decides what happens next."""
    if outcome not in ("succeeded", "failed"):
        return  # it will be retried
    action, jid, provider, problem = job["action"], job["id"], name(account), current(conn, account["id"])

    if outcome == "failed":
        kind, text = {
            "check": ("check_failed", f"We could not read the account status at {provider}. A person will look."),
            "fix_payment": ("payment_failed", f"{provider} did not accept the new card, or the repair could not finish. A person will take over."),
        }.get(action, (f"{action}_failed", TITLES.get(f"{action}_failed", "A job failed") + "."))
        if problem:
            move(conn, problem["id"], "needs_person", text, jid)
        else:
            open_incident(conn, account["id"], kind, "robot", "needs_person", text, jid)
        return

    if action == "fix_payment":
        if problem:
            move(conn, problem["id"], "verifying", f"New card saved. Now confirming with {provider} in a separate check.", jid)
        jobs.request(conn, account["id"], "check")
    elif action == "check":
        _after_check(conn, jid, account, provider, problem, result)
    elif problem and (action == "cancel" and result == "cancelled" or
                      action == "activate" and problem["kind"] == "activate_failed"):
        move(conn, problem["id"], "verified", f"{provider} confirms: the account is {result}.", jid)


def _after_check(conn, jid, account, provider, problem, result) -> None:
    if result == "payment_failed":
        text = f"{provider} could not charge the card, so it paused the service."
        if problem is None:
            problem = conn.execute("SELECT * FROM incidents WHERE id = ?", (
                open_incident(conn, account["id"], "payment_failed", "robot", "checking", text, jid)[0],)).fetchone()
        else:
            conn.execute("UPDATE incidents SET kind = 'payment_failed' WHERE id = ?", (problem["id"],))
            note(conn, problem["id"], text, jid)
        if problem["auto_fixes"] == 0:
            conn.execute("UPDATE incidents SET auto_fixes = 1 WHERE id = ?", (problem["id"],))
            jobs.request(conn, account["id"], "fix_payment")
            move(conn, problem["id"], "fixing", "Issuing a new card and saving it with the provider.")
        else:
            move(conn, problem["id"], "needs_person", "The automatic repair did not hold. A person will take over.", jid)
    elif result == "active":
        if problem is None:
            return
        if problem["kind"] == "reported":
            move(conn, problem["id"], "needs_person",
                 f"{provider} says the account is active and paid, so there is nothing the robot can repair. "
                 "A person will look at your message.", jid)
        elif problem["kind"] != "cancel_failed":
            move(conn, problem["id"], "verified", f"Checked again: {provider} says the account is active.", jid)
    elif account["status"] != "cancelled":  # we believed it was live, the provider disagrees
        text = f"{provider} says the account is {result.replace('_', ' ')}. The robot will not buy it again by itself."
        if problem:
            move(conn, problem["id"], "needs_person", text, jid)
        else:
            open_incident(conn, account["id"], "access_lost", "robot", "needs_person", text, jid)
