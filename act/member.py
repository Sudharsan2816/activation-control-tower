"""What a member sees: pick services, watch them being set up, and get proof of everything after that.

  /               choose a bundle
  /my/{token}     the member's portal. The token is the only key to it, like a magic link
Every status here was read from the provider or from a job that is running now. Nothing is assumed.
"""
import json
import re
import uuid
from html import escape
from urllib.parse import quote

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from act import accounts, autocancel, care, db, jobs, triage, vault
from act.config import PROVIDERS
from act.redact import redact
from act.ui import clock, icon, live, median, member_page, pill, seconds

router = APIRouter()
STAGES = ["Creating your account", "Confirming the email address", "Choosing the plan and paying", "Confirming with {name}"]
STAGE_OF = {"open_signup": 0, "submit_signup": 0, "open_login": 0, "submit_login": 0, "enter_code": 1,
            "choose_plan": 2, "pay": 2}


# ---------- choosing a bundle ----------

@router.get("/", response_class=HTMLResponse)
def shop(msg: str | None = None):
    tiles = "".join(
        f'<label>{icon(key)}<span><b>{p["name"]}</b><span class="muted">{p["what"]}, ${p["price"]:.2f} a month</span></span>'
        f'<input type="checkbox" name="providers" value="{key}" data-price="{p["price"]}" checked></label>'
        for key, p in PROVIDERS.items())
    body = f"""<h1>All your subscriptions, set up for you</h1>
<p class="sub">Pick your services. We open the accounts, pay the providers, and keep checking that everything works.</p>
<form method="post" action="/order"><input type="hidden" name="order_id" value="{uuid.uuid4()}">
<fieldset class="pick"><legend class="muted" style="margin-bottom:10px">Your bundle</legend>{tiles}</fieldset>
<div class="card row"><label for="name">Your name</label><input type="text" id="name" name="name" required maxlength="60" autocomplete="off">
<span class="right"><b class="num" id="total" style="font-size:22px"></b> a month, one bill</span>
<button class="primary" id="go">Set up my bundle</button></div></form>
<script>
const boxes = [...document.querySelectorAll("[data-price]")];
function add() {{ const on = boxes.filter(b => b.checked);
  total.textContent = "$" + on.reduce((s, b) => s + +b.dataset.price, 0).toFixed(2); go.disabled = !on.length; }}
boxes.forEach(b => b.addEventListener("change", add)); add();
</script>"""
    return member_page("Choose your bundle", body, msg=msg)


@router.post("/order")
def order(order_id: uuid.UUID = Form(...), name: str = Form(...), providers: list[str] = Form(default=[])):
    chosen = [p for p in PROVIDERS if p in providers]
    if not chosen or not name.strip():
        return RedirectResponse("/?msg=" + quote("Enter your name and pick at least one service."), status_code=303)
    with db.open_db() as conn:
        token, _ = accounts.place_order(conn, str(order_id), name.strip()[:60], chosen)
    return RedirectResponse(f"/my/{token}", status_code=303)


# ---------- the portal ----------

def load_member(conn, token: str):
    row = conn.execute("SELECT * FROM members WHERE token = ?", (token,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such page")
    return row


def load_account(conn, token: str, account_id: int):
    """Only this member's own accounts, whatever id is in the URL."""
    row = conn.execute("SELECT * FROM provider_accounts WHERE id = ? AND member_id = ?",
                       (account_id, load_member(conn, token)["id"])).fetchone()
    if row is None:
        raise HTTPException(404, "no such service")
    return row


def usual_time(conn, provider: str) -> str:
    """The promise we make is measured, not guessed: the median of the last setups at this provider."""
    took = [r[0] for r in conn.execute(
        "SELECT (julianday(j.updated_at) - julianday(j.created_at)) * 86400 FROM jobs j"
        " JOIN provider_accounts a ON a.id = j.account_id WHERE a.provider = ? AND j.action = 'activate'"
        " AND j.status = 'succeeded' ORDER BY j.updated_at DESC LIMIT 20", (provider,))]
    return f"Recent setups took about {seconds(max(1, median(took)))}." if took else ""


def progress(conn, job, provider: str) -> str:
    p = PROVIDERS[provider]
    if p["adapter"] == "api":
        stages, now = [f"Creating your account through {p['name']}’s partner connection"], 0
    else:
        stages = [s.format(name=p["name"]) for s in STAGES]
        steps = conn.execute("SELECT step, status FROM job_steps WHERE job_id = ?", (job["id"],)).fetchall()
        now = max([STAGE_OF.get(s["step"], 0) for s in steps], default=0)
        if any(s["step"] == "pay" and s["status"] == "ok" for s in steps):
            now = 3
    items = "".join(f'<li class="{"done" if i < now else "now" if i == now else ""}">{escape(s)}</li>' for i, s in enumerate(stages))
    extra = {"waiting_human": f"{p['name']} asked for a security check. Someone on our team has been asked to complete it.",
             "retry_wait": f"{p['name']} did not respond as expected. We are trying again in a moment.",
             }.get(job["status"]) or usual_time(conn, provider)
    return f'<ul class="stages">{items}</ul><p class="muted">{extra}</p>'


def proof(conn, account_id: int, p: dict) -> str:
    """When did the provider itself last confirm the status, and the picture of it."""
    job = conn.execute("SELECT * FROM jobs WHERE account_id = ? AND status = 'succeeded'"
                       " ORDER BY updated_at DESC, rowid DESC LIMIT 1", (account_id,)).fetchone()
    if job is None:
        return ""
    shot = conn.execute("SELECT screenshot FROM job_steps WHERE job_id = ? AND screenshot IS NOT NULL"
                        " ORDER BY id DESC LIMIT 1", (job["id"],)).fetchone()
    link = (f' <a href="/screenshots/{job["id"]}/{shot["screenshot"].rsplit("/", 1)[-1]}" target="_blank">See {p["name"]}’s page</a>'
            if shot else " through its partner connection.")
    return f'<p class="muted">Confirmed by {p["name"]} at {clock(job["updated_at"])}{"." if shot else ""}{link}</p>'


def history(conn, incident) -> str:
    rows = conn.execute("SELECT * FROM incident_events WHERE incident_id = ? ORDER BY id", (incident["id"],)).fetchall()
    return '<ul class="log">' + "".join(f"<li>{clock(r['created_at'])}<div>{escape(r['text'])}</div></li>" for r in rows) + "</ul>"


def cancel_log(conn, plan) -> str:
    rows = conn.execute("SELECT * FROM auto_cancel_events WHERE auto_cancel_id = ? ORDER BY id", (plan["id"],)).fetchall()
    return '<ul class="log">' + "".join(f"<li>{clock(r['created_at'])}<div>{escape(r['text'])}</div></li>" for r in rows) + "</ul>"


def planned_cancel(conn, token: str, a, plan, p: dict) -> str:
    """The notice the member sees, with the one button that stops it."""
    if plan["status"] == "notified":
        # The end time only, no "in 42 s": text that changes every second makes the live refresh redraw the card
        # every second, and the Keep active button would be replaced under the member's cursor.
        return (f'<p><b>We plan to cancel {p["name"]}</b> at {clock(plan["cancel_at"])}, '
                f'because {escape(plan["reason"])}. That saves ${p["price"]:.2f} a month.</p>'
                f'<form method="post" action="/my/{token}/{a["id"]}/keep"><button class="primary">Keep active</button>'
                f' <span class="muted small">Keeps it, and we won’t cancel it automatically again.</span></form>'
                + cancel_log(conn, plan))
    return (f"<p>Cancelling with {p['name']}. It shows as cancelled only after a separate check reads it on "
            f"{p['name']}’s own page.</p>" + cancel_log(conn, plan))


def service_card(conn, token: str, a) -> str:
    p = PROVIDERS[a["provider"]]
    running = {r["action"]: r for r in conn.execute(
        "SELECT * FROM jobs WHERE account_id = ? AND status NOT IN ('succeeded', 'failed')", (a["id"],))}
    problem = care.current(conn, a["id"])
    last = conn.execute("SELECT * FROM incidents WHERE account_id = ? ORDER BY id DESC LIMIT 1", (a["id"],)).fetchone()
    plan = autocancel.latest(conn, a["id"])

    if problem:
        status, text = pill(problem["status"]), f"<p><b>{care.TITLES[problem['kind']]}</b></p>{history(conn, problem)}"
    elif plan and plan["status"] in autocancel.OPEN:
        status = pill("cancel_soon" if plan["status"] == "notified" else "cancelling")
        text = planned_cancel(conn, token, a, plan, p)
    elif "activate" in running and running["activate"]["status"] == "pending_approval":
        status, text = pill("pending_approval"), "<p>Our team has to approve this setup before it starts.</p>"
    elif "activate" in running:
        status, text = '<span class="pill blue">Setting up</span>', progress(conn, running["activate"], a["provider"])
    elif "cancel" in running:
        waiting = running["cancel"]["status"] == "waiting_human"
        status = '<span class="pill blue">Cancelling</span>'
        text = f"<p>{'Someone on our team has been asked to check a step with ' + p['name'] if waiting else 'Cancelling with ' + p['name'] + ' now'}. " \
               "It shows as cancelled only after they confirm it.</p>"
    else:
        offer = conn.execute("SELECT options FROM jobs WHERE account_id = ? AND action = 'cancel' AND status = 'succeeded'"
                             " ORDER BY updated_at DESC LIMIT 1", (a["id"],)).fetchone()
        kept = a["status"] == "active" and offer and json.loads(offer["options"]).get("retention") == "accept_offer"
        status = pill(a["status"])
        text = ("<p>Kept, with the discount they offered.</p>" if kept else "") + proof(conn, a["id"], p)
        if last and last["status"] in care.DONE:
            text += f'<details><summary class="muted">Last problem: {care.TITLES[last["kind"]].lower()}, {pill(last["status"])}</summary>{history(conn, last)}</details>'
        if plan:
            text += f'<details><summary class="muted">Automatic cancellation: {pill("auto_" + plan["status"])}</summary>{cancel_log(conn, plan)}</details>'

    actions = ""
    if a["status"] in ("active", "payment_failed") and "cancel" not in running and not (plan and plan["status"] in autocancel.OPEN[1:]):
        base = f"/my/{token}/{a['id']}"
        offer = "" if p["adapter"] == "api" or a["status"] != "active" else (
            '<label class="opt"><input type="radio" name="policy" value="accept_offer"> Keep it if they offer a discount</label>')
        actions = f"""<details><summary>Sign-in details</summary><p class="muted">Use these at {p['name']}.</p>
<p>Email <code>{escape(a['email_alias'])}</code></p><p>Password <code data-pw>hidden</code> <button type="button" onclick="show(this, '{base}/password')">Show</button></p></details>
<details><summary>Something is wrong</summary><form method="post" action="{base}/report">
<label for="m{a['id']}">What happened?</label><textarea id="m{a['id']}" name="message" required maxlength="500"></textarea>
<p class="muted small">We check the account with {p['name']} as soon as you send this.</p><button class="primary">Send and check now</button></form></details>
<details><summary>Cancel</summary><form method="post" action="{base}/cancel">
<label class="opt"><input type="radio" name="policy" value="cancel" checked> Cancel, whatever they offer</label>{offer}
<button class="danger">Cancel {p['name']}</button></form></details>"""
    return (f'<section class="card svc">{icon(a["provider"])}<div class="body">'
            + live(f"s{a['id']}", f'<div class="head"><h3>{p["name"]}</h3>{status}</div>{text}')
            + live(f"a{a['id']}", actions, cls="acts") + "</div></section>")


@router.get("/my/{token}", response_class=HTMLResponse)
def portal(token: str, msg: str | None = None):
    with db.open_db() as conn:
        m = load_member(conn, token)
        accts = conn.execute("SELECT * FROM provider_accounts WHERE member_id = ? ORDER BY id", (m["id"],)).fetchall()
        cards = "".join(service_card(conn, token, a) for a in accts)
    on = [a for a in accts if a["status"] in ("active", "payment_failed")]
    setting_up = sum(a["status"] == "none" for a in accts)
    line = f"{sum(a['status'] == 'active' for a in on)} of {len(accts)} services working. ${sum(PROVIDERS[a['provider']]['price'] for a in on):.2f} a month, one bill."
    if setting_up:
        line += " You can close this page. Setup continues without it."
    body = f"""<h1>{escape(m['full_name'])}’s subscriptions</h1>{live("sum", line, "p", "sub")}{cards}
<script>
async function show(button, url) {{
  const r = await (await fetch(url, {{method: "POST"}})).json();
  button.previousElementSibling.textContent = r.password; button.remove();
}}
</script>"""
    return member_page("Your subscriptions", body, m["full_name"], msg)


@router.post("/my/{token}/{account_id}/password")
def password(token: str, account_id: int):
    with db.open_db() as conn:
        secret = vault.get(conn, load_account(conn, token, account_id)["password_secret"])
    return JSONResponse({"password": secret.reveal()}, headers={"Cache-Control": "no-store"})


@router.post("/my/{token}/{account_id}/report")
def report(token: str, account_id: int, message: str = Form(..., max_length=500)):
    message = redact(re.sub(r"\s+", " ", message).strip())  # a pasted card number is never stored
    with db.open_db() as conn:
        account = load_account(conn, token, account_id)
    if not message or account["status"] not in ("active", "payment_failed"):
        return RedirectResponse(f"/my/{token}", status_code=303)
    category, by = triage.sort(message)  # may call a model, so never inside a transaction
    with db.open_db() as conn:
        care.report(conn, account, message, category, by)
    msg = ("We are checking the account now. A message never cancels anything: to end the service, use its Cancel button."
           if category == "cancel" else "We are checking the account now. This page shows what we find.")
    return RedirectResponse(f"/my/{token}?msg={quote(msg)}", status_code=303)


@router.post("/my/{token}/{account_id}/cancel")
def cancel(token: str, account_id: int, policy: str = Form("cancel")):
    if policy not in ("cancel", "accept_offer"):
        raise HTTPException(422, "unknown choice")
    with db.open_db() as conn:
        account = load_account(conn, token, account_id)
        if account["status"] in ("active", "payment_failed"):
            jobs.request(conn, account_id, "cancel", {"retention": policy})
    return RedirectResponse(f"/my/{token}", status_code=303)


@router.post("/my/{token}/{account_id}/keep")
def keep(token: str, account_id: int):
    with db.open_db() as conn:
        account = load_account(conn, token, account_id)
        kept = autocancel.keep(conn, account["id"])
    name = PROVIDERS[account["provider"]]["name"]
    msg = (f"Kept. We won’t cancel {name} automatically again." if kept
           else f"Too late to stop it: the cancellation with {name} has already started.")
    return RedirectResponse(f"/my/{token}?msg={quote(msg)}", status_code=303)
