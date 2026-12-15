"""The job runner: several workers, each takes one job at a time, runs its flow, decides what happens next.

Run:  python -m act.runner          (keeps polling for jobs)
      python -m act.runner --once   (stops when nothing is runnable)
"""
import argparse
import json
import logging
import os
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from act import autocancel, care, db, flows, handoff, heal, jobs, partner
from act.config import CHECK_EVERY_S, CONTROL_TOWER_URL, PROVIDERS, SESSION_DIR, WORKERS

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


def finish(job, account, outcome: str, result: str | None = None, error: str | None = None) -> str:
    """Save how the job ended AND what follows from it in ONE transaction: a crash can't
    leave a failed job that nobody was told about. Returns the job's new status."""
    with db.open_db() as conn:
        if outcome == "error":  # retry, or give up when the attempts run out
            outcome = jobs.schedule_retry(conn, job, error)
        else:
            jobs.mark(conn, job["id"], outcome, error, result)
        if outcome == "succeeded":
            conn.execute("UPDATE provider_accounts SET status = ? WHERE id = ?", (result, account["id"]))
        care.after_job(conn, job, account, outcome, result, error)
        autocancel.after_job(conn, job, account, outcome, result)
    return outcome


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
            jlog(job, "WAITING FOR HUMAN: %s -> live view %s/handoffs/%d",
                 exc, CONTROL_TOWER_URL, handoff_id)
            if not handoff.wait_for_human(run.page, handoff_id):
                raise flows.PermanentError(f"nobody solved the {exc.where} CAPTCHA in time")
            with db.open_db() as conn:
                jobs.mark(conn, job["id"], "running")
            jlog(job, "RESUMED: the wall is gone, continuing in the same browser")
        except heal.NeedsRepair as need:
            repair_with_approval(run, job, need)  # raises PermanentError unless a person says yes
    raise flows.PermanentError(f"more than {MAX_HANDOFFS} hand-offs in one job")


def repair_with_approval(run: flows.Run, job, need: heal.NeedsRepair) -> None:
    """A button was renamed. Get a proposal, check it in code, then wait for a person's yes or no.
    On yes we just return: the flow runs again and find_button() picks up the approved name."""
    proposal, source = heal.propose(need)
    problem = heal.validate(need, proposal)
    if problem:
        raise flows.PermanentError(f"{need}; {problem}. Update the script.")
    with db.open_db() as conn:
        handoff_id = conn.execute("INSERT INTO handoffs (job_id, kind, step) VALUES (?, 'repair', ?)",
                                  (job["id"], need.scripted)).lastrowid
        heal.save_proposal(conn, handoff_id, need, proposal, source)
        jobs.mark(conn, job["id"], "waiting_human", str(need))
    jlog(job, "WAITING FOR APPROVAL: '%s' -> '%s' proposed by %s: %s/handoffs/%d",
         need.scripted, proposal.button, source, CONTROL_TOWER_URL, handoff_id)
    answer = handoff.wait_for_decision(run.page, handoff_id)
    if answer != "resolved":
        raise flows.PermanentError(f"repair '{need.scripted}' -> '{proposal.button}' was {answer}")
    with db.open_db() as conn:
        jobs.mark(conn, job["id"], "running")
    jlog(job, "RESUMED: repair approved, continuing in the same browser")


def run_api_job(job, account) -> None:
    """Partner-API path: same job table, same retries, no browser at all."""
    with db.open_db() as conn:
        attempt_id = conn.execute(
            "INSERT INTO job_attempts (job_id, provider, action, session_kind) VALUES (?, ?, ?, 'api')",
            (job["id"], account["provider"], job["action"])).lastrowid
        step_id = jobs.start_step(conn, job["id"], "partner_api")
    jlog(job, "start action=%s provider=%s attempt=%d/%d via PARTNER API", job["action"],
         account["provider"], job["attempts"], job["max_attempts"])
    outcome, detail = "failed", None
    try:
        final_status = partner.ACTIONS[job["action"]](job, account)
    except flows.PermanentError as exc:
        finish(job, account, "failed", error=str(exc))
        detail = str(exc)
        jlog(job, "FAILED (permanent): %s", exc)
    except Exception as exc:
        detail = str(exc)
        outcome = finish(job, account, "error", error=f"{type(exc).__name__}: {exc}"[:500])
        jlog(job, "%s after error: %s", outcome.upper(), exc)
    else:
        outcome = finish(job, account, "succeeded", final_status)
        detail = f"The provider answered: {final_status.replace('_', ' ')}"
        jlog(job, "SUCCEEDED via partner API: provider status '%s'", final_status)
    finally:
        with db.open_db() as conn:
            conn.execute("UPDATE job_attempts SET outcome = ?, finished_at = datetime('now') WHERE id = ?",
                         (outcome, attempt_id))
            jobs.finish_step(conn, step_id, "ok" if outcome == "succeeded" else "error", detail)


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
    # A routine scheduled check always runs hidden and at full speed, even in watch mode:
    # it opens every account in turn, and a window popping up for each would only distract.
    routine = bool(options.get("auto"))
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=routine or os.environ.get("ACT_HEADLESS", "1") == "1",
            executable_path=os.environ.get("ACT_BROWSER_EXECUTABLE") or None,
            slow_mo=0 if routine else int(os.environ.get("ACT_SLOW_MO_MS", "0")),  # so people can follow the robot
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
            finish(job, account, "failed", error=str(exc))
            jlog(job, "FAILED (permanent): %s", exc)
        except Exception as exc:
            # TransientError, Playwright timeouts, and anything unknown: retry, but attempts
            # are capped, so a broken page can't retry forever.
            outcome = finish(job, account, "error", error=f"{type(exc).__name__}: {exc}"[:500])
            jlog(job, "%s after error: %s", outcome.upper(), exc)
        else:
            SESSION_DIR.mkdir(parents=True, exist_ok=True)
            new_state = SESSION_DIR / f"account-{account['id']}.json"
            context.storage_state(path=str(new_state))  # cookies = a login; treat as a secret
            os.chmod(new_state, 0o600)
            with db.open_db() as conn:
                conn.execute("INSERT OR REPLACE INTO browser_sessions (account_id, storage_state_path, last_used_at)"
                             " VALUES (?, ?, datetime('now'))", (account["id"], str(new_state)))
            outcome = finish(job, account, "succeeded", final_status)
            jlog(job, "SUCCEEDED: provider status '%s', session saved for reuse", final_status)
        finally:
            with db.open_db() as conn:
                conn.execute("UPDATE job_attempts SET captcha_walls = ?, outcome = ?, finished_at = datetime('now')"
                             " WHERE id = ?", (run.captcha_walls, outcome, attempt_id))
            context.close()
            browser.close()


def run_safely(job) -> None:
    """One broken job (say, the browser won't start) must not stop the worker for everyone else."""
    try:
        run_job(job)
    except Exception as exc:
        log.exception("job %s crashed outside its flow", job["id"][:8])
        with db.open_db() as conn:
            account = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (job["account_id"],)).fetchone()
        finish(job, account, "error", error=f"{type(exc).__name__}: {exc}"[:500])


def work(once: bool = False) -> None:
    while True:
        try:
            with db.open_db() as conn:
                job = jobs.claim_next(conn)
            if job is not None:
                run_safely(job)
                continue
            if once:
                return
        except Exception:
            log.exception("worker error, carrying on")
        time.sleep(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="one worker, exit when no job is runnable")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    db.init()
    recover_stuck_jobs()
    if args.once:
        return work(once=True)
    for n in range(WORKERS):  # threads are enough: a worker spends its time waiting for web pages
        threading.Thread(target=work, name=f"worker-{n + 1}", daemon=True).start()
    log.info("%d workers, each live account is checked every %d s", WORKERS, CHECK_EVERY_S)
    while True:
        try:
            with db.open_db() as conn:
                care.schedule_checks(conn)
                autocancel.start_due(conn)  # notices that have ended become ordinary cancel jobs
        except Exception:
            log.exception("could not schedule checks or cancellations, trying again")
        time.sleep(5)


if __name__ == "__main__":
    main()
