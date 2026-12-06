"""The dashboard: is the automation healthy, and are we seeing fewer CAPTCHAs?

  /                 success rate per provider, CAPTCHA rate (new vs reused session),
                    hand-off queue and time-to-solve, latest jobs
  /jobs/{id}        one job's step-by-step trace with (masked) screenshots
"""
import re
from html import escape

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

from act import db
from act.config import SCREENSHOT_DIR

router = APIRouter()

STYLE = """<style>
 body { font-family: system-ui, sans-serif; margin: 24px; color: #222; }
 h2 { margin-top: 28px; } table { border-collapse: collapse; font-size: 14px; }
 td, th { border: 1px solid #ccc; padding: 4px 10px; text-align: left; }
 th { background: #f3f3f3; } .num { text-align: right; } .bad { color: #b00020; font-weight: 600; }
 .ok { color: #137333; font-weight: 600; } img { max-width: 360px; border: 1px solid #999; }
</style>"""


def pct(part: int, whole: int) -> str:
    return f"{100 * part / whole:.0f}%" if whole else "-"


def table(headers: list[str], rows: list[list[str]]) -> str:
    head = "".join(f"<th>{h}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><tr>{head}</tr>{body or '<tr><td colspan=9>none yet</td></tr>'}</table>"


@router.get("/", response_class=HTMLResponse)
def dashboard():
    with db.open_db() as conn:
        success = conn.execute("""
            SELECT a.provider,
                   SUM(j.status = 'succeeded') AS ok, SUM(j.status = 'failed') AS failed,
                   SUM(j.status IN ('queued','running','retry_wait','waiting_human')) AS in_flight
              FROM jobs j JOIN provider_accounts a ON a.id = j.account_id
             GROUP BY a.provider ORDER BY a.provider""").fetchall()
        captcha = conn.execute("""
            SELECT provider, action, session_kind, COUNT(*) AS attempts,
                   SUM(captcha_walls > 0) AS with_wall
              FROM job_attempts GROUP BY provider, action, session_kind
             ORDER BY provider, action, session_kind""").fetchall()
        by_step = conn.execute("""
            SELECT provider, step, session_kind, COUNT(*) AS walls
              FROM captcha_events GROUP BY provider, step, session_kind ORDER BY provider, step""").fetchall()
        hand = conn.execute("""
            SELECT SUM(status = 'open') AS open, SUM(status = 'resolved') AS resolved,
                   SUM(status = 'expired') AS expired,
                   AVG(CASE WHEN status = 'resolved'
                       THEN (julianday(resolved_at) - julianday(created_at)) * 86400 END) AS avg_s
              FROM handoffs""").fetchone()
        latest = conn.execute("""
            SELECT j.*, a.provider FROM jobs j JOIN provider_accounts a ON a.id = j.account_id
             ORDER BY j.created_at DESC LIMIT 15""").fetchall()

    success_rows = [[r["provider"], str(r["ok"]), str(r["failed"]), str(r["in_flight"]),
                     pct(r["ok"], r["ok"] + r["failed"])] for r in success]
    captcha_rows = [[r["provider"], r["action"], r["session_kind"], str(r["attempts"]), str(r["with_wall"]),
                     f'<span class="{"bad" if r["with_wall"] else "ok"}">{pct(r["with_wall"], r["attempts"])}</span>']
                    for r in captcha]
    step_rows = [[r["provider"], r["step"], r["session_kind"], str(r["walls"])] for r in by_step]
    job_rows = [[f'<a href="/jobs/{j["id"]}">{j["id"][:8]}</a>', j["provider"], j["action"],
                 escape(j["status"]), f'{j["attempts"]}/{j["max_attempts"]}', escape(j["result"] or ""),
                 escape((j["last_error"] or "")[:70]), j["trace_id"]] for j in latest]
    avg = f'{hand["avg_s"]:.0f} s' if hand["avg_s"] is not None else "-"

    return f"""<!doctype html><meta charset=utf-8><title>Activation Control Tower</title>
<meta http-equiv="refresh" content="5">{STYLE}
<h1>Activation Control Tower</h1>
<p><a href="/handoffs">Hand-off queue</a> | <a href="/inbox">Code inbox</a> | refreshes every 5 s</p>
<h2>Success rate per provider</h2>
{table(["provider", "succeeded", "failed", "in flight", "success rate"], success_rows)}
<h2>CAPTCHA rate: attempts that hit a wall</h2>
<p>A reused session (saved login) skips the login page, so it should show 0% at login.</p>
{table(["provider", "action", "session", "attempts", "hit a wall", "CAPTCHA rate"], captcha_rows)}
<h3>Walls by step</h3>
{table(["provider", "step", "session", "walls"], step_rows)}
<h2>Human hand-offs</h2>
<p>open <b>{hand["open"] or 0}</b> | solved <b>{hand["resolved"] or 0}</b> |
 expired <b>{hand["expired"] or 0}</b> | average time to solve <b>{avg}</b></p>
<h2>Latest jobs</h2>
{table(["job", "provider", "action", "status", "attempts", "result", "last error", "trace id"], job_rows)}"""


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(job_id: str):
    with db.open_db() as conn:
        job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if job is None:
            raise HTTPException(404, "no such job")
        steps = conn.execute("SELECT * FROM job_steps WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
        attempts = conn.execute("SELECT * FROM job_attempts WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
    def shot(s):
        if not s["screenshot"]:
            return ""
        url = f"/screenshots/{job_id}/{s['screenshot'].rsplit('/', 1)[-1]}"
        return f'<a href="{url}"><img src="{url}" alt="{escape(s["step"])}"></a>'
    step_rows = [[s["started_at"], escape(s["step"]),
                  f'<span class="{"ok" if s["status"] == "ok" else "bad"}">{s["status"]}</span>',
                  escape(s["detail"] or ""), shot(s)] for s in steps]
    attempt_rows = [[str(i + 1), a["session_kind"], str(a["captcha_walls"]), escape(a["outcome"] or "running"),
                     a["started_at"]] for i, a in enumerate(attempts)]
    return f"""<!doctype html><meta charset=utf-8><title>Job {job_id[:8]}</title>{STYLE}
<p><a href="/">&larr; dashboard</a></p>
<h1>Job {job_id[:8]}: {job["action"]} ({escape(job["status"])})</h1>
<p>trace id <code>{job["trace_id"]}</code> | idempotency key <code>{escape(job["idempotency_key"])}</code>
 | options <code>{escape(job["options"] or "{}")}</code> | result <b>{escape(job["result"] or "-")}</b></p>
<h2>Attempts</h2>{table(["#", "session", "CAPTCHA walls", "outcome", "started"], attempt_rows)}
<h2>Steps</h2><p>Password and card fields are masked in every screenshot.</p>
{table(["time (UTC)", "step", "status", "detail", "screenshot"], step_rows)}"""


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
