"""The operator page: add members, start activate / cancel jobs, flip the fake providers' CAPTCHA
switches. Buttons only CREATE jobs; the runner process does the work. Pressing a button
twice is safe: the job's idempotency key returns the existing job.
(Local demo: no login. A real operator console needs auth and an audit log.)
"""
from html import escape
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, RedirectResponse

from act import accounts, db, jobs
from act.config import PROVIDERS
from act.ui import layout, pill, table

router = APIRouter()


def back(msg: str) -> RedirectResponse:
    return RedirectResponse(f"/members?msg={quote(msg)}", status_code=303)


def provider_switches() -> dict[str, dict | None]:
    out = {}
    for name, cfg in PROVIDERS.items():
        try:
            out[name] = httpx.post(cfg["base_url"] + "/admin/api/settings", json={}, timeout=2).json()
        except httpx.HTTPError:
            out[name] = None  # provider not running
    return out


@router.get("/members", response_class=HTMLResponse)
def members_page(msg: str | None = None):
    with db.open_db() as conn:
        rows = conn.execute("""
            SELECT m.id AS member_id, m.full_name, a.id AS account_id, a.provider, a.email_alias, a.status,
                   (SELECT j.id FROM jobs j WHERE j.account_id = a.id ORDER BY j.updated_at DESC LIMIT 1) AS last_job,
                   (SELECT j.action || ':' || j.status FROM jobs j WHERE j.account_id = a.id
                     ORDER BY j.updated_at DESC LIMIT 1) AS last_state,
                   (SELECT 1 FROM browser_sessions s WHERE s.account_id = a.id) AS has_session
              FROM members m JOIN provider_accounts a ON a.member_id = m.id
             ORDER BY m.id DESC, a.provider""").fetchall()

    account_rows = []
    for r in rows:
        adapter = PROVIDERS[r["provider"]]["adapter"]
        last = ""
        if r["last_job"]:
            action, status = r["last_state"].split(":")
            last = f'<a href="/jobs/{r["last_job"]}">{action}</a> {pill(status)}'
        actions = (
            f'<form class="inline" method="post" action="/ui/accounts/{r["account_id"]}/activate">'
            f'<button class="primary">Activate</button></form>'
            f'<form class="inline" method="post" action="/ui/accounts/{r["account_id"]}/cancel">'
            '<select name="policy" title="what to do with the retention offer">'
            '<option value="cancel">cancel</option><option value="accept_offer">accept offer</option></select>'
            '<label class="muted" title="ignore the saved login"><input type="checkbox" name="fresh" value="1"> fresh</label>'
            '<button class="danger">Cancel</button></form>')
        account_rows.append([
            f'{escape(r["full_name"])} <span class="muted">#{r["member_id"]}</span>',
            f'{r["provider"]} {pill("api") if adapter == "api" else ""}',
            f'<span class="muted">{escape(r["email_alias"])}</span>',
            pill(r["status"]),
            pill("reused") if r["has_session"] else '<span class="muted">-</span>',
            last, actions])

    switch_rows = []
    for name, s in provider_switches().items():
        if s is None:
            switch_rows.append([name, '<span class="muted">not running</span>', ""])
            continue
        buttons = "".join(
            f'<form class="inline" method="post" action="/ui/providers/{name}/captcha">'
            f'<input type="hidden" name="which" value="{which}">'
            f'<input type="hidden" name="on" value="{0 if s[f"captcha_{which}"] else 1}">'
            f'<button>{which}: {"ON" if s[f"captcha_{which}"] else "off"}</button></form>'
            for which in ("signup", "login"))
        switch_rows.append([name, f'adapter {pill("api") if PROVIDERS[name]["adapter"] == "api" else "browser"}', buttons])

    checkboxes = "".join(f'<label><input type="checkbox" name="providers" value="{p}" checked> {p}</label> '
                         for p in PROVIDERS)
    body = f"""<h1>Members &amp; jobs</h1>
<p class="sub">Buttons create jobs; the runner does the work. Pressing twice returns the same job (idempotency key).</p>
<form class="row" method="post" action="/ui/members">
  <input type="text" name="name" placeholder="member name" required> {checkboxes}
  <button class="primary">Add member</button></form>
<h2>Accounts</h2>
{table(["member", "provider", "email alias", "account", "saved login", "last job", "actions"], account_rows,
       "no members yet: add one above")}
<h2>Fake provider CAPTCHA switches</h2>
<p class="sub">Click to toggle. This is the provider's side: it decides when to show a wall.</p>
{table(["provider", "", "CAPTCHA"], switch_rows)}"""
    return layout("Members & jobs", body, active="/members", refresh=4, msg=msg)


@router.post("/ui/members")
def add_member(name: str = Form(...), providers: list[str] = Form(default=[])):
    chosen = [p for p in providers if p in PROVIDERS]
    if not chosen:
        return back("Pick at least one provider.")
    with db.open_db() as conn:
        member_id = accounts.create_member(conn, name.strip()[:60])
        for p in chosen:
            accounts.create_provider_account(conn, member_id, p)
    return back(f"Added {name} with {', '.join(chosen)}.")


@router.post("/ui/accounts/{account_id}/activate")
def ui_activate(account_id: int):
    with db.open_db() as conn:
        job, created = jobs.create_job(conn, account_id, "activate")
    return back(f"Activation job {job['id'][:8]} {'queued' if created else 'already exists, not created again'}.")


@router.post("/ui/accounts/{account_id}/cancel")
def ui_cancel(account_id: int, policy: str = Form("cancel"), fresh: str | None = Form(None)):
    if policy not in ("cancel", "accept_offer"):
        return back("Unknown policy.")
    options = {"retention": policy, "fresh_session": fresh is not None}
    with db.open_db() as conn:
        job, created = jobs.create_job(conn, account_id, "cancel", "1", options)
    return back(f"Cancel job {job['id'][:8]} {'queued' if created else 'already exists, not created again'}.")


@router.post("/ui/providers/{name}/captcha")
def ui_switch(name: str, which: str = Form(...), on: int = Form(...)):
    if name not in PROVIDERS or which not in ("signup", "login"):
        return back("Unknown switch.")
    httpx.post(PROVIDERS[name]["base_url"] + "/admin/api/settings", json={f"captcha_{which}": bool(on)}, timeout=2)
    return back(f"{name}: CAPTCHA at {which} is now {'ON' if on else 'off'}.")
