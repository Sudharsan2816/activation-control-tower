"""The operations console: is the automation healthy, what is it doing now, and where is a person needed?
(Local build: no login. A real one needs staff sign-in and an audit log.)

  /ops            measured results        /ops/runs      every job      /jobs/{id}   one job, step by step
  /ops/problems   problems and their fix  /ops/members   accounts       /codes       verification codes
"""
import json
import re
from html import escape
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from act import care, db, inbox, jobs
from act.config import CHECK_EVERY_S, PROVIDERS, SCREENSHOT_DIR
from act.ui import VERB, clock, layout, live, median, pct, pill, seconds, service, stats, table

router = APIRouter()
JOBS = """SELECT j.*, a.provider, m.full_name, (julianday(j.updated_at) - julianday(j.created_at)) * 86400 AS took,
          (SELECT session_kind FROM job_attempts t WHERE t.job_id = j.id ORDER BY t.id DESC LIMIT 1) AS path,
          (SELECT COUNT(*) FROM handoffs h WHERE h.job_id = j.id) AS people
          FROM jobs j JOIN provider_accounts a ON a.id = j.account_id JOIN members m ON m.id = a.member_id """
PROBLEMS = """SELECT i.*, a.provider, m.full_name, m.token, (julianday(i.resolved_at) - julianday(i.created_at)) * 86400 AS took
              FROM incidents i JOIN provider_accounts a ON a.id = i.account_id JOIN members m ON m.id = a.member_id """
ROUTINE = "j.action = 'check' AND j.status = 'succeeded' AND json_extract(j.options, '$.auto') = 1"


def job_table(rows) -> str:
    return table(["Run", "Member", "How", "Status", "People needed", "Time", "Updated"], [[
        f'<a href="/jobs/{j["id"]}">{VERB[j["action"]]} {PROVIDERS[j["provider"]]["name"]}</a>', escape(j["full_name"]),
        pill(j["path"]) if j["path"] else "-", pill(j["status"]), str(j["people"]),
        seconds(j["took"]) if j["status"] in ("succeeded", "failed") else "-", clock(j["updated_at"])] for j in rows])


def problem_table(rows, empty: str) -> str:
    return table(["Problem", "Service", "Member", "Found by", "Status", "Time to resolve", "Found"], [[
        f'<a href="/ops/problems/{i["id"]}">{care.TITLES[i["kind"]]}</a>', service(i["provider"]), escape(i["full_name"]),
        "The robot" if i["source"] == "robot" else "The member", pill(i["status"]), seconds(i["took"]),
        clock(i["created_at"])] for i in rows], empty)


def cancel_table(rows) -> str:
    def run(job_id, label):
        return f'<a href="/jobs/{job_id}">{label}</a>' if job_id else "-"
    return table(["Member", "Service", "Why", "Status", "Notice ends", "Cancel", "Confirmed by"], [[
        escape(c["full_name"]), service(c["provider"]), escape(c["reason"]), pill("auto_" + c["status"]),
        "-" if c["status"] == "kept" else clock(c["cancel_at"]),
        run(c["job_id"], "the cancel run"), run(c["check_job_id"], "a separate check")] for c in rows],
        "None planned. Sandbox → Make a service look unused.")


@router.get("/ops", response_class=HTMLResponse)
def overview():
    with db.open_db() as conn:
        done = conn.execute(JOBS + "WHERE j.status IN ('succeeded', 'failed')").fetchall()
        problems = conn.execute(PROBLEMS).fetchall()
        live_accounts = conn.execute("SELECT COUNT(*) FROM provider_accounts WHERE status = 'active'").fetchone()[0]
        walls = conn.execute("SELECT provider, session_kind, COUNT(*) AS n, SUM(captcha_walls > 0) AS walls FROM job_attempts"
                             " GROUP BY provider, session_kind ORDER BY provider, session_kind").fetchall()
        latest = conn.execute(JOBS + f"WHERE NOT ({ROUTINE}) ORDER BY j.updated_at DESC, j.rowid DESC LIMIT 8").fetchall()
        attention = conn.execute(PROBLEMS + "WHERE i.status = 'needs_person' ORDER BY i.id").fetchall()
        handoffs = conn.execute("SELECT COUNT(*) FROM handoffs WHERE status = 'open'").fetchone()[0]
        planned = conn.execute("""SELECT c.*, a.provider, m.full_name FROM auto_cancels c JOIN provider_accounts a ON a.id = c.account_id
                                  JOIN members m ON m.id = a.member_id ORDER BY c.id DESC LIMIT 8""").fetchall()

    setups = [j for j in done if j["action"] == "activate"]
    ok = [j for j in setups if j["status"] == "succeeded"]
    checks = [j for j in done if j["action"] == "check"]
    fixed = [i for i in problems if i["status"] == "verified"]
    by_robot = sum(i["source"] == "robot" for i in problems)
    numbers = stats([
        ("Services live", str(live_accounts), f"each checked every {seconds(CHECK_EVERY_S)}" if CHECK_EVERY_S < 5400
         else f"each checked every {CHECK_EVERY_S / 3600:.0f} h"),
        ("Setups that succeeded", pct(len(ok), len(setups)), f"{len(ok)} of {len(setups)}"),
        ("Median setup time", seconds(median([j["took"] for j in ok])), "from order to confirmed, waiting included"),
        ("Problems the robot found first", f"{by_robot} of {len(problems)}", f"{len(checks)} status checks so far"),
        ("Verified fixes", str(len(fixed)), f"median {seconds(median([i['took'] for i in fixed]))} from found to confirmed" if fixed else "none needed yet"),
    ])
    times = {p: median([j["took"] for j in ok if j["provider"] == p]) for p in PROVIDERS}
    longest = max([t for t in times.values() if t] or [1])
    bars = "".join(f'{service(p)}<span><i style="width:{100 * (t or 0) / longest:.0f}%"></i></span><b class="num">{seconds(t)}</b>'
                   for p, t in times.items())
    wall_rows = [[service(w["provider"]), pill(w["session_kind"]), str(w["n"]), str(w["walls"]), f"<b>{pct(w['walls'], w['n'])}</b>"] for w in walls]
    waiting = ""
    if handoffs:
        waiting += f'<div class="card row"><b>{handoffs} {"run is" if handoffs == 1 else "runs are"} paused for a person.</b><a class="btn primary right" href="/handoffs">Open hand-offs</a></div>'
    if attention:
        waiting += problem_table(attention, "")
    body = f"""<h1>Overview</h1><p class="sub">Every number is measured from the runs on this system.</p>{live("numbers", numbers)}
<h2>Needs a person</h2>{live("waiting", waiting or '<p class="muted">Nobody is needed right now.</p>')}
<h2>Automatic cancellations</h2><p class="sub">A notice first; the member can keep the service. Cancelled only after a separate check reads it.</p>
{live("planned", cancel_table(planned))}
<h2>Latest runs</h2>{live("latest", job_table(latest))}
<h2>Median setup time by service</h2>{live("times", bars, cls="card bars")}
<h2>How often a CAPTCHA appears</h2><p class="sub">A saved login skips the login page. The partner API has no pages at all.</p>
{live("walls", table(["Service", "How", "Attempts", "Hit a CAPTCHA", "Rate"], wall_rows))}"""
    return layout("Overview", body)


@router.get("/ops/runs", response_class=HTMLResponse)
def runs(show: Literal["work", "all"] = "work"):
    where = f"WHERE NOT ({ROUTINE}) " if show == "work" else ""
    with db.open_db() as conn:
        rows = conn.execute(JOBS + where + "ORDER BY j.updated_at DESC, j.rowid DESC LIMIT 60").fetchall()
    tabs = "".join(f'<a href="/ops/runs?show={k}" class="{"on" if k == show else ""}">{label}</a>'
                   for k, label in (("work", "Without healthy routine checks"), ("all", "Everything")))
    return layout("Runs", f'<h1>Runs</h1><nav style="margin:10px 0 16px">{tabs}</nav>{live("runs", job_table(rows))}', "/ops/runs")


STEP = {"open_signup": "Open the signup page", "submit_signup": "Create the account", "open_login": "Open the login page",
        "submit_login": "Log in", "read_status": "Read the status", "enter_code": "Enter the emailed code", "choose_plan": "Choose the plan",
        "pay": "Pay with the virtual card", "open_account": "Open the account page", "start_cancel": "Press cancel",
        "retention_cancel": "Refuse the offer", "retention_accept_offer": "Accept the offer", "replace_card": "Save a new card",
        "partner_api": "Call the partner API", "approved": "Approved by a person"}


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(job_id: str):
    with db.open_db() as conn:
        job = conn.execute(JOBS + "WHERE j.id = ?", (job_id,)).fetchone()
        if job is None:
            raise HTTPException(404, "no such run")
        steps = conn.execute("SELECT * FROM job_steps WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
        attempts = conn.execute("SELECT * FROM job_attempts WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
        handoff = conn.execute("SELECT id FROM handoffs WHERE job_id = ? AND status = 'open'", (job_id,)).fetchone()

    items = ""
    for s in steps:
        shot = f"/screenshots/{job_id}/{s['screenshot'].rsplit('/', 1)[-1]}" if s["screenshot"] else ""
        detail = f'<div class="detail">{escape(s["detail"])}</div>' if s["detail"] else ""
        items += (f'<li><button type="button" data-shot="{shot}"{"" if shot else " disabled"}>'
                  f'{escape(STEP.get(s["step"], s["step"]))}{pill(s["status"])}</button>{detail}</li>')
    state = f'{pill(job["status"])} {pill(job["path"]) if job["path"] else ""}'
    if handoff:
        state += f' <a class="btn primary" href="/handoffs/{handoff["id"]}">Help this run</a>'
    if job["last_error"] and job["status"] != "succeeded":
        state += f' <span class="muted">{escape(job["last_error"])}</span>'
    attempt_rows = [[str(i + 1), pill(a["session_kind"]), str(a["captcha_walls"]), pill(a["outcome"] or "running"),
                     clock(a["started_at"]), clock(a["finished_at"])] for i, a in enumerate(attempts)]
    api = PROVIDERS[job["provider"]]["adapter"] == "api"
    viewer = ('<p>No browser was needed. This provider has a partner API.</p>' if api else
              '<section class="card viewer"><div class="bar muted" id="cap">Waiting for the first page</div>'
              '<img id="shot" alt="What the robot saw at this step" hidden></section>')
    body = f"""<p><a href="/ops/runs">All runs</a></p><h1>{VERB[job["action"]]} {PROVIDERS[job["provider"]]["name"]} for {escape(job["full_name"])}</h1>
{live("state", state, cls="row")}<br>
<div class="run">{live("steps", items or '<li class="detail">Not started yet</li>', "ul", "card steps")}<div>{viewer}</div></div>
<h2>Attempts</h2>{live("attempts", table(["#", "How", "CAPTCHAs", "Outcome", "Started", "Finished"], attempt_rows))}
<p class="muted small" style="margin-top:16px">Passwords and card fields are blacked out before a picture is saved.
Trace <code>{job["trace_id"]}</code> Idempotency key <code>{escape(job["idempotency_key"])}</code></p>
<script>
let picked = null;  // a step the person chose; until then, follow the robot
function draw() {{
  const img = document.getElementById("shot"); if (!img) return;
  const all = [...document.querySelectorAll("[data-shot]")].filter(b => b.dataset.shot);
  const b = all.find(x => x.dataset.shot === picked) || all.at(-1); if (!b) return;
  all.forEach(x => x.classList.toggle("on", x === b));
  if (img.getAttribute("src") !== b.dataset.shot) img.src = b.dataset.shot;
  img.hidden = false; cap.textContent = b.firstChild.textContent;
}}
document.addEventListener("click", e => {{ const b = e.target.closest("[data-shot]"); if (b) {{ picked = b.dataset.shot; b.blur(); draw(); }} }});
document.addEventListener("fresh", draw); draw();
</script>"""
    return layout(f"Run {job_id[:8]}", body, "/ops/runs")


# ---------- problems ----------

@router.get("/ops/problems", response_class=HTMLResponse)
def problem_list():
    with db.open_db() as conn:
        rows = conn.execute(PROBLEMS + "ORDER BY i.status = 'needs_person' DESC, i.id DESC LIMIT 60").fetchall()
    return layout("Problems", f"""<h1>Problems</h1><p class="sub">“Verified fixed” means a separate check read the right status from the provider.
A repair that only ran without errors does not count.</p>{live("problems", problem_table(rows, "No problems found yet."))}""", "/ops/problems")


def load_problem(conn, problem_id: int):
    row = conn.execute(PROBLEMS + "WHERE i.id = ?", (problem_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such problem")
    return row


RETRY = {"payment_failed": ("fix_payment", "Try another new card"), "activate_failed": ("activate", "Try the setup again"),
         "cancel_failed": ("cancel", "Try the cancellation again")}


@router.get("/ops/problems/{problem_id}", response_class=HTMLResponse)
def problem_detail(problem_id: int, msg: str | None = None):
    with db.open_db() as conn:
        i = load_problem(conn, problem_id)
        events = conn.execute("SELECT * FROM incident_events WHERE incident_id = ? ORDER BY id", (problem_id,)).fetchall()
    log = "".join(f'<li>{clock(e["created_at"])}<div>{escape(e["text"])}'
                  f'{f""" <a href="/jobs/{e["job_id"]}">See the run</a>""" if e["job_id"] else ""}</div></li>' for e in events)
    acts = ""
    if i["status"] == "needs_person":
        choices = [RETRY[i["kind"]]] if i["kind"] in RETRY else []
        choices.append(("check", "Check again"))
        acts = '<h2>What next?</h2><div class="row">' + "".join(
            f'<form method="post" action="/ops/problems/{problem_id}/do"><input type="hidden" name="action" value="{a}">'
            f'<button class="{"primary" if n == 0 else ""}">{label}</button></form>' for n, (a, label) in enumerate(choices)) + "</div>"
        acts += f"""<form class="card" style="margin-top:16px" method="post" action="/ops/problems/{problem_id}/close">
<label for="note">Close with a note to the member</label><p class="muted small">It will show as closed by a person, not as verified.</p>
<textarea id="note" name="note" required maxlength="500"></textarea><p></p><button>Close the problem</button></form>"""
    sorted_as = f'<p class="muted">Message sorted as <b>{escape(i["category"].replace("_", " "))}</b> by {escape(i["triaged_by"])}.</p>' if i["category"] else ""
    body = f"""<p><a href="/ops/problems">All problems</a></p><h1>{live("title", care.TITLES[i["kind"]], "span")}</h1>
<p class="sub">{service(i["provider"])} for <a href="/my/{i["token"]}">{escape(i["full_name"])}</a>. Found by {"the robot" if i["source"] == "robot" else "the member"}.</p>
{live("pstate", pill(i["status"]) + sorted_as)}{live("plog", f'<ul class="log">{log}</ul>', cls="card")}{live("pacts", acts)}"""
    return layout("Problem", body, "/ops/problems", msg)


@router.post("/ops/problems/{problem_id}/do")
def problem_do(problem_id: int, action: Literal["check", "fix_payment", "activate", "cancel"] = Form(...)):
    with db.open_db() as conn:
        i = load_problem(conn, problem_id)
        if i["status"] != "needs_person" or action not in ("check", RETRY.get(i["kind"], ("",))[0]):
            raise HTTPException(409, "this problem is not waiting for that")
        last = conn.execute("SELECT options FROM jobs WHERE account_id = ? AND action = ? ORDER BY rowid DESC LIMIT 1",
                            (i["account_id"], action)).fetchone()
        options = json.loads(last["options"] or "{}") if last and action == "cancel" else {}  # keep the member's choice
        job, _ = jobs.request(conn, i["account_id"], action, options)
        if job["status"] == "pending_approval":  # an AI client had asked for the same thing: this click is the approval
            jobs.approve(conn, job["id"], "the operations console")
        care.move(conn, problem_id, "checking" if action == "check" else "fixing",
                  f"A person asked the robot to {VERB[action].lower().removesuffix(' for')} again.".replace("set up", "run the setup"))
    return RedirectResponse(f"/ops/problems/{problem_id}", status_code=303)


@router.post("/ops/problems/{problem_id}/close")
def problem_close(problem_id: int, note: str = Form(..., max_length=500)):
    with db.open_db() as conn:
        if load_problem(conn, problem_id)["status"] != "needs_person" or not note.strip():
            raise HTTPException(409, "only a problem waiting for a person can be closed, with a note")
        care.move(conn, problem_id, "closed", f"Our team: {note.strip()}")
    return RedirectResponse(f"/ops/problems/{problem_id}", status_code=303)


# ---------- members, codes, screenshots ----------

@router.get("/ops/members", response_class=HTMLResponse)
def member_list(msg: str | None = None):
    with db.open_db() as conn:
        rows = conn.execute("""SELECT a.*, m.full_name, m.token, (SELECT MAX(updated_at) FROM jobs j WHERE j.account_id = a.id
                               AND j.status = 'succeeded') AS seen, (SELECT status FROM jobs j WHERE j.account_id = a.id AND j.action = 'activate'
                               AND j.status NOT IN ('succeeded', 'failed') LIMIT 1) AS setting_up, EXISTS (SELECT 1 FROM browser_sessions s WHERE s.account_id = a.id) AS login
                               FROM provider_accounts a JOIN members m ON m.id = a.member_id ORDER BY m.id DESC, a.id""").fetchall()
    out = [[f'<a href="/my/{r["token"]}">{escape(r["full_name"])}</a>', service(r["provider"]), pill(r["setting_up"] or r["status"]),
            pill("api") if PROVIDERS[r["provider"]]["adapter"] == "api" else pill("reused") if r["login"] else "-", clock(r["seen"]),
            f'<form method="post" action="/ops/accounts/{r["id"]}/check"><button>Check now</button></form>' if r["status"] != "none" else ""]
           for r in rows]
    return layout("Members", f"""<h1>Members</h1><p class="sub">A name opens that member’s own portal.</p>
{live("members", table(["Member", "Service", "Status", "How we reach it", "Last confirmed", ""], out, "No members yet."))}""", "/ops/members", msg)


@router.post("/ops/accounts/{account_id}/check")
def check_now(account_id: int):
    with db.open_db() as conn:
        if conn.execute("SELECT 1 FROM provider_accounts WHERE id = ?", (account_id,)).fetchone() is None:
            raise HTTPException(404, "no such account")
        job, _ = jobs.request(conn, account_id, "check")
    return RedirectResponse(f"/jobs/{job['id']}", status_code=303)


@router.get("/codes", response_class=HTMLResponse)
def codes():
    with db.open_db() as conn:
        rows = conn.execute("SELECT * FROM verification_codes ORDER BY received_at DESC LIMIT 30").fetchall()
    out = [[clock(r["received_at"]), service(r["provider"]) if r["provider"] in PROVIDERS else escape(r["provider"]), escape(r["email_alias"]),
            f"<code>{inbox.mask(r['code'])}</code>", f'<a href="/jobs/{r["claimed_by_job"]}">See the run</a>' if r["claimed_by_job"] else pill("unclaimed")]
           for r in rows]
    return layout("Code inbox", f"""<h1>Code inbox</h1><p class="sub">Verification codes arrive as signed webhooks. Each code is used by exactly one run.</p>
{live("codes", table(["Received", "From", "To", "Code", "Used by"], out))}""", "/codes")


SAFE_JOB = re.compile(r"^[0-9a-f-]{36}$")
SAFE_FILE = re.compile(r"^\d{2,4}-[a-z_]+\.png$")


@router.get("/screenshots/{job_id}/{name}")
def screenshot(job_id: str, name: str):
    # Only exact job-id/filename shapes: a request like ../../dev.env can't escape the folder.
    if not SAFE_JOB.match(job_id) or not SAFE_FILE.match(name):
        raise HTTPException(400, "bad screenshot path")
    path = SCREENSHOT_DIR / job_id / name
    if not path.exists():
        raise HTTPException(404, "no such screenshot")
    return FileResponse(path, media_type="image/png")
