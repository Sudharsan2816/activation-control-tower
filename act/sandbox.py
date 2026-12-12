"""The sandbox plays the PROVIDERS' side: CAPTCHAs, a renamed button, a refused card, a failed monthly charge.
It only changes the fake provider sites. The robot is not told and has to find out by itself.
One button is not a provider's: "Mark as unused" stands in for the usage data a real system would have.
"""
from html import escape
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

from act import autocancel, db
from act.config import AUTO_CANCEL_NOTICE_S
from act.config import PROVIDERS
from act.ui import layout, seconds, service, table

router = APIRouter()
SWITCHES = {"captcha_signup": "CAPTCHA at signup", "captcha_login": "CAPTCHA at login",
            "redesign": "Cancel buttons renamed", "decline_cards": "Refuses every card"}


def provider_call(name: str, path: str, body: dict) -> dict:
    resp = httpx.post(PROVIDERS[name]["base_url"] + path, json=body, timeout=3)
    resp.raise_for_status()
    return resp.json()


def back(msg: str) -> RedirectResponse:
    return RedirectResponse(f"/sandbox?msg={quote(msg)}", status_code=303)


@router.get("/sandbox", response_class=HTMLResponse)
def sandbox(msg: str | None = None):
    rows = []
    for name, p in PROVIDERS.items():
        try:
            on = provider_call(name, "/admin/api/settings", {})
        except httpx.HTTPError:
            rows.append([service(name)] + ["not running"] * len(SWITCHES))
            continue
        cells = [service(name)]
        for which in SWITCHES:
            if p["adapter"] == "api" and which != "decline_cards":
                cells.append('<span class="muted">no pages</span>')
                continue
            cells.append(f'<form method="post" action="/sandbox/{name}/switch"><input type="hidden" name="which" value="{which}">'
                         f'<input type="hidden" name="on" value="{0 if on.get(which) else 1}">'
                         f'<button class="{"primary" if on.get(which) else ""}" aria-pressed="{str(bool(on.get(which))).lower()}" '
                         f'aria-label="{p["name"]}: {SWITCHES[which]}">{"On" if on.get(which) else "Off"}</button></form>')
        rows.append(cells)
    with db.open_db() as conn:
        accts = conn.execute("SELECT a.id, a.provider, m.full_name FROM provider_accounts a JOIN members m ON m.id = a.member_id"
                             " WHERE a.status = 'active' ORDER BY m.id DESC, a.id").fetchall()
    options = "".join(f'<option value="{a["id"]}">{escape(a["full_name"])}, {PROVIDERS[a["provider"]]["name"]}</option>' for a in accts)
    body = f"""<h1>Sandbox</h1><p class="sub">This page plays the providers, which are simulated. The robot is not told about anything you change here.</p>
<h2>Make a monthly charge fail</h2><form class="card row" method="post" action="/sandbox/fail-payment"><label for="acct">Whose service?</label>
<select id="acct" name="account_id">{options}</select><button class="primary"{"" if accts else " disabled"}>Fail the charge</button></form>
<h2>Make a service look unused</h2><p class="sub">In a real system this signal comes from usage data. It can only start a notice
({seconds(AUTO_CANCEL_NOTICE_S)} here); the member can keep the service until it ends.</p>
<form class="card row" method="post" action="/sandbox/mark-unused"><label for="unused">Whose service?</label>
<select id="unused" name="account_id">{options}</select><button class="primary"{"" if accts else " disabled"}>Mark as unused</button></form>
<h2>Change how a provider behaves</h2>{table(["Provider", *SWITCHES.values()], rows)}"""
    return layout("Sandbox", body, "/sandbox", msg)


@router.post("/sandbox/{name}/switch")
def switch(name: str, which: str = Form(...), on: int = Form(...)):
    if name not in PROVIDERS or which not in SWITCHES:
        raise HTTPException(404, "no such switch")
    try:
        provider_call(name, "/admin/api/settings", {which: bool(on)})
    except httpx.HTTPError:
        return back(f"{PROVIDERS[name]['name']} is not running.")
    return back(f"{PROVIDERS[name]['name']}: “{SWITCHES[which]}” is {'on' if on else 'off'}.")


@router.post("/sandbox/fail-payment")
def fail_payment(account_id: int = Form(...)):
    with db.open_db() as conn:
        a = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (account_id,)).fetchone()
    if a is None:
        raise HTTPException(404, "no such account")
    try:
        changed = provider_call(a["provider"], "/admin/api/fail-payment", {"email": a["email_alias"]})["changed"]
    except httpx.HTTPError:
        return back(f"{PROVIDERS[a['provider']]['name']} is not running.")
    return back(f"{PROVIDERS[a['provider']]['name']} paused the service. The robot will find it at its next check."
                if changed else "That account is not active at the provider.")


@router.post("/sandbox/mark-unused")
def mark_unused(account_id: int = Form(...)):
    with db.open_db() as conn:
        a = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (account_id,)).fetchone()
        if a is None:
            raise HTTPException(404, "no such account")
        try:
            autocancel.plan(conn, account_id, "it hasn’t been used for 45 days (the sandbox says so)", "sandbox")
        except ValueError as exc:
            return back(f"{PROVIDERS[a['provider']]['name']}: {exc}.")
    return back(f"{PROVIDERS[a['provider']]['name']}: the member has been told it will be cancelled in "
                f"{seconds(AUTO_CANCEL_NOTICE_S)} unless they keep it.")
