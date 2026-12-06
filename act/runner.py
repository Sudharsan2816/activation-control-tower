"""The job runner: takes one job at a time, runs its browser flow, decides what happens next.

Run:  python -m act.runner          (keeps polling for jobs)
      python -m act.runner --once   (stops when nothing is runnable)
"""
import argparse
import logging
import os
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from act import db, flows, jobs

log = logging.getLogger("act.runner")
SESSION_DIR = Path(os.environ.get("ACT_DATA_DIR", "data")) / "sessions"


def jlog(job, msg: str, *args) -> None:
    # Every log line carries the job's trace id, so one grep shows the whole story.
    log.info("[trace=%s job=%s] " + msg, job["trace_id"], job["id"][:8], *args)


def recover_stuck_jobs() -> None:
    """If the runner crashed mid-job, that job is stuck in 'running'. Put it back.
    (Safe because flows are state-driven. With MANY runners you'd use a lease +
    heartbeat instead, so you don't steal a job another runner is still working on.)"""
    with db.open_db() as conn:
        n = conn.execute("UPDATE jobs SET status = 'retry_wait', next_run_at = datetime('now'),"
                         " last_error = 'runner restarted' WHERE status = 'running'").rowcount
    if n:
        log.warning("recovered %d job(s) left running by a previous crash", n)


def run_job(job) -> None:
    with db.open_db() as conn:
        account = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (job["account_id"],)).fetchone()
    jlog(job, "start action=%s provider=%s attempt=%d/%d", job["action"], account["provider"],
         job["attempts"], job["max_attempts"])

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=os.environ.get("ACT_HEADLESS", "1") == "1",
            executable_path=os.environ.get("ACT_BROWSER_EXECUTABLE") or None,
        )
        context = browser.new_context()  # a clean browser profile per job: no leaks between accounts
        page = context.new_page()
        page.set_default_timeout(10_000)  # every wait gives up after 10 s instead of hanging
        run = flows.Run(job, account, page)
        try:
            flows.ACTIONS[job["action"]](run)
        except flows.NeedsHuman as exc:
            with db.open_db() as conn:
                jobs.mark(conn, job["id"], "waiting_human", str(exc))
                conn.execute("INSERT INTO handoffs (job_id, step) VALUES (?, ?)", (job["id"], exc.where))
                conn.execute("INSERT INTO captcha_events (job_id, provider, step, session_kind)"
                             " VALUES (?, ?, ?, 'new')", (job["id"], account["provider"], exc.where))
            jlog(job, "WAITING FOR HUMAN: %s", exc)  # stage 3: keep the browser open + live view
        except flows.PermanentError as exc:
            with db.open_db() as conn:
                jobs.mark(conn, job["id"], "failed", str(exc))
            jlog(job, "FAILED (permanent): %s", exc)
        except (flows.TransientError, PlaywrightError, Exception) as exc:
            # Unknown errors are treated as transient, but attempts are capped, so a
            # broken page can't retry forever. (Your Alpha gap, fixed.)
            with db.open_db() as conn:
                new_status = jobs.schedule_retry(conn, job, f"{type(exc).__name__}: {exc}"[:500])
            jlog(job, "%s after error: %s", new_status.upper(), exc)
        else:
            SESSION_DIR.mkdir(parents=True, exist_ok=True)
            state_path = SESSION_DIR / f"account-{account['id']}.json"
            context.storage_state(path=str(state_path))  # cookies = a login; treat as a secret
            os.chmod(state_path, 0o600)
            with db.open_db() as conn:
                conn.execute("INSERT OR REPLACE INTO browser_sessions (account_id, storage_state_path)"
                             " VALUES (?, ?)", (account["id"], str(state_path)))
                conn.execute("UPDATE provider_accounts SET status = 'active' WHERE id = ?", (account["id"],))
                jobs.mark(conn, job["id"], "succeeded")
            jlog(job, "SUCCEEDED, session saved for reuse")
        finally:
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
