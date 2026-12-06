"""Read-only pages: is the automation healthy, and are we seeing fewer CAPTCHAs?

  /               KPI cards, success per provider, CAPTCHA rate (new / reused / api), latest jobs
  /jobs/{id}      one job: attempts, every step with its masked screenshot
  /codes          the verification-code inbox (codes masked)
"""
import re
from html import escape

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

from act import db, inbox
from act.config import SCREENSHOT_DIR
from act.ui import card, layout, pct, pill, table

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def dashboard(msg: str | None = None):
    with db.open_db() as conn:
        totals = conn.execute(
            "SELECT SUM(status = 'succeeded') AS ok, SUM(status = 'failed') AS failed,"
            " SUM(status IN ('queued','running','retry_wait','waiting_human')) AS in_flight FROM jobs").fetchone()
        by_kind = {r["session_kind"]: r for r in conn.execute(
            "SELECT session_kind, COUNT(*) AS n, SUM(captcha_walls > 0) AS walls FROM job_attempts"
            " GROUP BY session_kind")}
        success = conn.execute("""
            SELECT a.provider, SUM(j.status = 'succeeded') AS ok, SUM(j.status = 'failed') AS failed,
                   SUM(j.status IN ('queued','running','retry_wait','waiting_human')) AS in_flight
              FROM jobs j JOIN provider_accounts a ON a.id = j.account_id
             GROUP BY a.provider ORDER BY a.provider""").fetchall()
        captcha = conn.execute("""
            SELECT provider, action, session_kind, COUNT(*) AS attempts, SUM(captcha_walls > 0) AS walls
              FROM job_attempts GROUP BY provider, action, session_kind
             ORDER BY provider, action, session_kind""").fetchall()
        hand = conn.execute("""
            SELECT SUM(status = 'open') AS open, SUM(status = 'resolved') AS solved,
                   AVG(CASE WHEN status = 'resolved'
                       THEN (julianday(resolved_at) - julianday(created_at)) * 86400 END) AS avg_s
              FROM handoffs""").fetchone()
        latest = conn.execute("""
            SELECT j.*, a.provider, m.full_name FROM jobs j
              JOIN provider_accounts a ON a.id = j.account_id JOIN members m ON m.id = a.member_id
             ORDER BY j.updated_at DESC LIMIT 12""").fetchall()

    def rate(kind: str) -> str:
        r = by_kind.get(kind)
        return pct(r["walls"], r["n"]) if r else "-"

    def attempts(kind: str) -> str:
        r = by_kind.get(kind)
        return f"{r['walls'] or 0} of {r['n']} attempts" if r else "no attempts yet"

    finished = (totals["ok"] or 0) + (totals["failed"] or 0)
    cards = "".join([
        card("Success rate", pct(totals["ok"], finished), f"{totals['ok'] or 0} succeeded, {totals['failed'] or 0} failed"),
        card("CAPTCHA rate, new browser", rate("new"), attempts("new")),
        card("CAPTCHA rate, reused session", rate("reused"), attempts("reused")),
        card("CAPTCHA rate, partner API", rate("api"), attempts("api")),
        card("Human hand-offs", str(hand["open"] or 0) + " open",
             f"{hand['solved'] or 0} solved, avg {hand['avg_s']:.0f} s" if hand["avg_s"] is not None else "none solved yet"),
    ])
    success_rows = [[r["provider"], str(r["ok"]), str(r["failed"]), str(r["in_flight"]),
                     pct(r["ok"], (r["ok"] or 0) + (r["failed"] or 0))] for r in success]
    captcha_rows = [[r["provider"], r["action"], pill(r["session_kind"]), str(r["attempts"]), str(r["walls"]),
                     f'<b>{pct(r["walls"], r["attempts"])}</b>'] for r in captcha]
    job_rows = [[f'<a href="/jobs/{j["id"]}">{j["id"][:8]}</a>', escape(j["full_name"]), j["provider"], j["action"],
                 pill(j["status"]), pill(j["result"]) if j["result"] else "", f'{j["attempts"]}/{j["max_attempts"]}',
                 f'<span class="muted">{escape((j["last_error"] or "")[:60])}</span>'] for j in latest]

    body = f"""<h1>Dashboard</h1><p class="sub">Refreshes every 5 s.</p>
<div class="cards">{cards}</div>
<h2>CAPTCHA rate by provider, action and session</h2>
<p class="sub">A reused session (saved login) skips the login page. The partner API has no pages at all.</p>
{table(["provider", "action", "session", "attempts", "hit a wall", "CAPTCHA rate"], captcha_rows)}
<h2>Success per provider</h2>
{table(["provider", "succeeded", "failed", "in flight", "success rate"], success_rows)}
<h2>Latest jobs</h2>
{table(["job", "member", "provider", "action", "status", "result", "attempts", "last error"], job_rows)}"""
    return layout("Dashboard", body, active="/", refresh=5, msg=msg)


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(job_id: str):
    with db.open_db() as conn:
        job = conn.execute("SELECT j.*, a.provider, a.email_alias FROM jobs j"
                           " JOIN provider_accounts a ON a.id = j.account_id WHERE j.id = ?", (job_id,)).fetchone()
        if job is None:
            raise HTTPException(404, "no such job")
        steps = conn.execute("SELECT * FROM job_steps WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
        attempts = conn.execute("SELECT * FROM job_attempts WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()

    def shot(s):
        if not s["screenshot"]:
            return ""
        url = f"/screenshots/{job_id}/{s['screenshot'].rsplit('/', 1)[-1]}"
        return f'<a href="{url}" target="_blank"><img class="shot" src="{url}" alt="{escape(s["step"])}"></a>'

    attempt_rows = [[str(i + 1), pill(a["session_kind"]), str(a["captcha_walls"]), pill(a["outcome"] or "running"),
                     a["started_at"]] for i, a in enumerate(attempts)]
    step_rows = [[s["started_at"][11:], f"<b>{escape(s['step'])}</b>", pill(s["status"]),
                  f'<span class="muted">{escape(s["detail"] or "")}</span>', shot(s)] for s in steps]
    running = job["status"] in ("queued", "running", "waiting_human", "retry_wait")
    body = f"""<p><a href="/members">&larr; members &amp; jobs</a></p>
<h1>{job["action"].title()} on {job["provider"]} {pill(job["status"])}</h1>
<p class="sub">{escape(job["email_alias"])} | result {pill(job["result"]) if job["result"] else "-"}</p>
<div class="row"><span>trace id <code>{job["trace_id"]}</code></span>
<span>idempotency key <code>{escape(job["idempotency_key"])}</code></span>
<span>options <code>{escape(job["options"] or "{}")}</code></span></div>
<h2>Attempts</h2>{table(["#", "session", "CAPTCHA walls", "outcome", "started (UTC)"], attempt_rows)}
<h2>Steps</h2><p class="sub">Password and card fields are masked in every screenshot.</p>
{table(["time (UTC)", "step", "status", "detail", "screenshot"], step_rows)}"""
    return layout(f"Job {job_id[:8]}", body, active="/members", refresh=3 if running else None)


@router.get("/codes", response_class=HTMLResponse)
def codes():
    with db.open_db() as conn:
        rows = conn.execute("SELECT * FROM verification_codes ORDER BY received_at DESC LIMIT 30").fetchall()
    table_rows = [[r["received_at"], r["provider"], escape(r["email_alias"]), f"<code>{inbox.mask(r['code'])}</code>",
                   f'<a href="/jobs/{r["claimed_by_job"]}">{r["claimed_by_job"][:8]}</a>' if r["claimed_by_job"]
                   else pill("unclaimed"), f'<span class="muted">{r["message_id"]}</span>'] for r in rows]
    body = f"""<h1>Code inbox</h1>
<p class="sub">Verification codes received by signed webhook. Each one is claimed by exactly one job. Codes are masked.</p>
{table(["received (UTC)", "provider", "to alias", "code", "claimed by job", "message id"], table_rows)}"""
    return layout("Code inbox", body, active="/codes", refresh=5)


SAFE_JOB = re.compile(r"^[0-9a-f-]{36}$")
SAFE_FILE = re.compile(r"^\d{2}-[a-z_]+\.png$")


@router.get("/screenshots/{job_id}/{name}")
def screenshot(job_id: str, name: str):
    # Only exact job-id/filename shapes: a request like ../../dev.env can't escape the folder.
    if not SAFE_JOB.match(job_id) or not SAFE_FILE.match(name):
        raise HTTPException(400, "bad screenshot path")
    path = SCREENSHOT_DIR / job_id / name
    if not path.exists():
        raise HTTPException(404, "no such screenshot")
    return FileResponse(path, media_type="image/png")
