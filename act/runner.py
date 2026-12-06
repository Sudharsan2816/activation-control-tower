"""The job runner: takes one job at a time, runs its browser flow, decides what happens next.

Run:  python -m act.runner          (keeps polling for jobs)
      python -m act.runner --once   (stops when nothing is runnable)
"""
import argparse
import json
import logging
import os
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from act import db, flows, handoff, jobs, partner
from act.config import PROVIDERS, SESSION_DIR

log = logging.getLogger("act.runner")
MAX_HANDOFFS = 3  # a signup wall then a login wall is normal; 3 walls in one job is not


def jlog(job, msg: str, *args) -> None:
    # Every log line carries the job's trace id, so one grep shows the whole story.
    log.info("[trace=%s job=%s] " + msg, job["trace_id"], job["id"][:8], *args)


def recover_stuck_jobs() -> None:
    """If the runner crashed mid-job, that job is stuck in 'running'. Put it back.
    (Safe because flows are state-driven. With MANY runners you'd use a lease +
    heartbeat instead, so you don't steal a job another runner is still working on.)"""
    with db.open_db() as conn:
        n = conn.execute("UPDATE jobs SET status = 'retry_wait', next_run_at = datetime('now'),"
                         " last_error = 'runner restarted' WHERE status IN ('running', 'waiting_human')").rowcount
        conn.execute("UPDATE handoffs SET status = 'expired', resolved_at = datetime('now') WHERE status = 'open'")
    if n:
        log.warning("recovered %d job(s) left running by a previous crash", n)


def saved_session(account_id: int) -> str | None:
    with db.open_db() as conn:
        row = conn.execute("SELECT storage_state_path FROM browser_sessions WHERE account_id = ?",
                           (account_id,)).fetchone()
    if row and Path(row["storage_state_path"]).exists():
        return row["storage_state_path"]
    return None


def run_with_handoffs(run: flows.Run, job, account) -> str:
    """Run the flow. On a CAPTCHA wall: pause, let a person solve it in the live view,
    then run the flow again IN THE SAME BROWSER. The flow is state-driven, so it simply
    carries on from where the account stands. Returns the provider's final status."""
    for _ in range(MAX_HANDOFFS + 1):
        try:
            return flows.ACTIONS[job["action"]](run)
        except flows.NeedsHuman as exc:
            run.captcha_walls += 1
            handoff_id = handoff.open_handoff(job["id"], exc.where)
            with db.open_db() as conn:
                jobs.mark(conn, job["id"], "waiting_human", str(exc))
                conn.execute("INSERT INTO captcha_events (job_id, provider, step, session_kind)"
                             " VALUES (?, ?, ?, ?)", (job["id"], account["provider"], exc.where, run.session_kind))
            jlog(job, "WAITING FOR HUMAN: %s -> live view http://127.0.0.1:8000/handoffs/%d",
                 exc, handoff_id)
            if not handoff.wait_for_human(run.page, handoff_id):
                raise flows.PermanentError(f"nobody solved the {exc.where} CAPTCHA in time")
            with db.open_db() as conn:
                jobs.mark(conn, job["id"], "running")
            jlog(job, "RESUMED: the wall is gone, continuing in the same browser")
    raise flows.PermanentError(f"more than {MAX_HANDOFFS} CAPTCHA walls in one job")


def run_api_job(job, account) -> None:
    """Partner-API path: same job table, same retries, no browser at all."""
    with db.open_db() as conn:
        attempt_id = conn.execute(
            "INSERT INTO job_attempts (job_id, provider, action, session_kind) VALUES (?, ?, ?, 'api')",
            (job["id"], account["provider"], job["action"])).lastrowid
    jlog(job, "start action=%s provider=%s attempt=%d/%d via PARTNER API", job["action"],
         account["provider"], job["attempts"], job["max_attempts"])
    outcome = "failed"
    try:
        final_status = partner.ACTIONS[job["action"]](job, account)
    except flows.PermanentError as exc:
        with db.open_db() as conn:
            jobs.mark(conn, job["id"], "failed", str(exc))
        jlog(job, "FAILED (permanent): %s", exc)
    except Exception as exc:
        with db.open_db() as conn:
            outcome = jobs.schedule_retry(conn, job, f"{type(exc).__name__}: {exc}"[:500])
        jlog(job, "%s after error: %s", outcome.upper(), exc)
    else:
        outcome = "succeeded"
        with db.open_db() as conn:
            conn.execute("UPDATE provider_accounts SET status = ? WHERE id = ?", (final_status, account["id"]))
            jobs.mark(conn, job["id"], "succeeded", result=final_status)
        jlog(job, "SUCCEEDED via partner API: provider status '%s'", final_status)
    finally:
        with db.open_db() as conn:
            conn.execute("UPDATE job_attempts SET outcome = ?, finished_at = datetime('now') WHERE id = ?",
                         (outcome, attempt_id))


def run_job(job) -> None:
    with db.open_db() as conn:
        account = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (job["account_id"],)).fetchone()
    if PROVIDERS[account["provider"]]["adapter"] == "api":
        return run_api_job(job, account)
    options = json.loads(job["options"] or "{}")
    state_path = None if options.get("fresh_session") else saved_session(account["id"])
    session_kind = "reused" if state_path else "new"
    with db.open_db() as conn:
        attempt_id = conn.execute(
            "INSERT INTO job_attempts (job_id, provider, action, session_kind) VALUES (?, ?, ?, ?)",
            (job["id"], account["provider"], job["action"], session_kind)).lastrowid
    jlog(job, "start action=%s provider=%s attempt=%d/%d session=%s", job["action"], account["provider"],
         job["attempts"], job["max_attempts"], session_kind)

    outcome = "failed"
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=os.environ.get("ACT_HEADLESS", "1") == "1",
            executable_path=os.environ.get("ACT_BROWSER_EXECUTABLE") or None,
        )
        # A separate browser profile per job: no cookies leak between members.
        # storage_state = the saved login (cookies) of THIS account, if we have one.
        context = browser.new_context(storage_state=state_path)
        page = context.new_page()
        page.set_default_timeout(10_000)  # every wait gives up after 10 s instead of hanging
        run = flows.Run(job, account, page, session_kind)
        try:
            final_status = run_with_handoffs(run, job, account)
        except flows.PermanentError as exc:
            with db.open_db() as conn:
                jobs.mark(conn, job["id"], "failed", str(exc))
            jlog(job, "FAILED (permanent): %s", exc)
        except Exception as exc:
            # TransientError, Playwright timeouts, and anything unknown: retry, but attempts
            # are capped, so a broken page can't retry forever. (Your Alpha gap, fixed.)
            with db.open_db() as conn:
                outcome = jobs.schedule_retry(conn, job, f"{type(exc).__name__}: {exc}"[:500])
            jlog(job, "%s after error: %s", outcome.upper(), exc)
        else:
            outcome = "succeeded"
            SESSION_DIR.mkdir(parents=True, exist_ok=True)
            new_state = SESSION_DIR / f"account-{account['id']}.json"
            context.storage_state(path=str(new_state))  # cookies = a login; treat as a secret
            os.chmod(new_state, 0o600)
            with db.open_db() as conn:
                conn.execute("INSERT OR REPLACE INTO browser_sessions (account_id, storage_state_path, last_used_at)"
                             " VALUES (?, ?, datetime('now'))", (account["id"], str(new_state)))
                conn.execute("UPDATE provider_accounts SET status = ? WHERE id = ?", (final_status, account["id"]))
                jobs.mark(conn, job["id"], "succeeded", result=final_status)
            jlog(job, "SUCCEEDED: provider status '%s', session saved for reuse", final_status)
        finally:
            with db.open_db() as conn:
                conn.execute("UPDATE job_attempts SET captcha_walls = ?, outcome = ?, finished_at = datetime('now')"
                             " WHERE id = ?", (run.captcha_walls, outcome, attempt_id))
            context.close()
            browser.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="exit when no job is runnable")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    db.init()
    recover_stuck_jobs()
    while True:
        with db.open_db() as conn:
            job = jobs.claim_next(conn)
        if job is None:
            if args.once:
                return
            time.sleep(1)
            continue
        run_job(job)


if __name__ == "__main__":
    main()
