"""The admin page: tick the faults you want, and watch the robot find them in a terminal on the same page.

/admin           provider behaviour (CAPTCHA, renamed buttons, refused cards) as checkboxes, one-off faults
                 (a failed charge, a CAPTCHA cancel, ...) to inject, and the terminal
/admin/api/...   the same for scripts: scripts/inject.ps1 and inject.sh use it

Like the sandbox, every fault only changes the simulated providers or starts what a member could start. The robot
is never told: it has to find each one through its own checks. A CAPTCHA is solved by a person, never by code.
(Local demo only: like /ops it has no login.)
"""
import threading
from html import escape
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from act import autocancel, db, jobs
from act.config import PROVIDERS
from act.sandbox import SWITCHES, provider_call
from act.ui import clock, layout, live, service

router = APIRouter()
BROWSER = [p for p, c in PROVIDERS.items() if c["adapter"] == "browser"]

# fault -> (what it is, what to watch for, providers it can hit, default provider)
FAULTS = {
    "payment": ("A monthly charge fails",
                "The provider pauses the service. The robot's scheduled check must find it, save a new card and verify.",
                list(PROVIDERS), "dailyread"),
    "decline": ("The provider refuses every card",
                "Turns on “refuses every card”, then fails a charge. The robot tries ONE new card, then hands it to a person.",
                list(PROVIDERS), "cinebox"),
    "captcha": ("CAPTCHA at login",
                "Turns on the provider's CAPTCHA, then cancels in a new browser that must log in. The robot pauses for a person.",
                BROWSER, "streamly"),
    "rename": ("Renamed cancel buttons",
               "The provider renames its cancel buttons, then a member cancels. The robot proposes a button; a person approves.",
               BROWSER, "streamly"),
    "unused": ("A service looks unused",
               "The member gets a notice with Keep active. When it runs out, the robot cancels and a separate check confirms.",
               list(PROVIDERS), "tunebox"),
}


class Problem(Exception):
    """A fault that can't be injected right now, in words for the page."""


def name(provider: str) -> str:
    return PROVIDERS[provider]["name"]


def applies(provider: str, which: str) -> bool:
    return PROVIDERS[provider]["adapter"] == "browser" or which == "decline_cards"  # an API has no pages


def switches() -> dict[str, dict | None]:
    out = {}
    for p in PROVIDERS:
        try:
            out[p] = provider_call(p, "/admin/api/settings", {})
        except httpx.HTTPError:
            out[p] = None   # not running
    return out


def log(conn, kind: str, label: str, text: str) -> None:
    """A line in the terminal that isn't followed afterwards, such as a switch turned on."""
    i = conn.execute("INSERT INTO injections (kind, label, settled, last_text) VALUES (?, ?, 1, ?)",
                     (kind, label, text)).lastrowid
    conn.execute("INSERT INTO injection_events (injection_id, text) VALUES (?, ?)", (i, text))


def set_switch(conn, provider: str, which: str, on: bool) -> None:
    try:
        provider_call(provider, "/admin/api/settings", {which: on})
    except httpx.HTTPError:
        raise Problem(f"{name(provider)} is not running")
    log(conn, "switch", name(provider), f"{SWITCHES[which]}: {'ON' if on else 'off'}")


def pick(conn, provider: str):
    """An active account with nothing going on: no job running, no open problem, no cancel notice, no fault."""
    for a in conn.execute("SELECT a.*, m.full_name FROM provider_accounts a JOIN members m ON m.id = a.member_id"
                          " WHERE a.provider = ? AND a.status = 'active' ORDER BY a.id", (provider,)).fetchall():
        busy = conn.execute(
            "SELECT 1 FROM jobs WHERE account_id = ? AND status NOT IN ('succeeded', 'failed')"
            " UNION SELECT 1 FROM incidents WHERE account_id = ? AND status NOT IN ('verified', 'closed')"
            " UNION SELECT 1 FROM auto_cancels WHERE account_id = ? AND status IN ('notified', 'cancelling', 'verifying')"
            " UNION SELECT 1 FROM injections WHERE account_id = ? AND settled = 0", (a["id"],) * 4).fetchone()
        if not busy:
            return a
    raise Problem(f"no {name(provider)} account is free right now: order one on the member site, or wait for the last fault")


def fail_charge(a) -> None:
    try:
        provider_call(a["provider"], "/admin/api/fail-payment", {"email": a["email_alias"]})
    except httpx.HTTPError:
        raise Problem(f"{name(a['provider'])} is not running")


def last_id(conn, table: str, account_id: int) -> int:
    return conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table} WHERE account_id = ?", (account_id,)).fetchone()[0]


def inject(fault: str, provider: str | None = None) -> int:
    """Inject one fault. Returns the injection's id; its progress shows in the terminal. Raises Problem."""
    if fault not in FAULTS:
        raise Problem(f"unknown fault '{fault}'")
    title, _, allowed, default = FAULTS[fault]
    provider = provider or default
    if provider not in allowed:
        raise Problem(f"“{title}” can't happen at {name(provider)}")
    with db.open_db() as conn:
        if fault == "decline":
            set_switch(conn, provider, "decline_cards", True)
        if fault == "captcha":
            set_switch(conn, provider, "captcha_login", True)
        if fault == "rename":
            set_switch(conn, provider, "redesign", True)
        a = pick(conn, provider)
        label = f"{title} · {a['full_name']}'s {name(provider)}"
        job_id, after = None, 0
        if fault in ("payment", "decline"):
            after = last_id(conn, "incidents", a["id"])
            fail_charge(a)
            text = "injected: the provider failed the charge and paused the service. The robot is not told."
        elif fault == "captcha":   # a new browser without the saved login, so it must log in and meet the wall
            job_id = jobs.request(conn, a["id"], "cancel", {"retention": "cancel", "fresh_session": True})[0]["id"]
            text = "injected: CAPTCHA on at login; cancelling in a new browser that must log in"
        elif fault == "rename":    # the same job the member's Cancel button starts
            job_id = jobs.request(conn, a["id"], "cancel", {"retention": "cancel"})[0]["id"]
            text = "injected: cancel buttons renamed; the member pressed Cancel"
        else:
            after = last_id(conn, "auto_cancels", a["id"])
            try:
                autocancel.plan(conn, a["id"], "it hasn’t been used for 45 days (the admin page says so)", "admin")
            except ValueError as exc:
                raise Problem(str(exc))
            text = "injected: marked unused; the member was sent a notice with Keep active"
        i = conn.execute("INSERT INTO injections (kind, label, account_id, job_id, after_id, last_text) VALUES (?, ?, ?, ?, ?, ?)",
                         (fault, label, a["id"], job_id, after, text)).lastrowid
        conn.execute("INSERT INTO injection_events (injection_id, text) VALUES (?, ?)", (i, text))
    return i


def clean() -> None:
    """Every provider behaves again. Faults already injected carry on (a failed charge stays failed until fixed)."""
    with db.open_db() as conn:
        for p, now in switches().items():
            for which in SWITCHES:
                if now and now.get(which) and applies(p, which):
                    set_switch(conn, p, which, False)
        log(conn, "switch", "All providers", "clean run: no CAPTCHA, buttons as scripted, cards accepted")


# ---------- following each fault: what the terminal prints ----------

def state(conn, i) -> tuple[str, bool]:
    """Where the robot is with one fault, in words, and whether it is settled."""
    if i["kind"] in ("payment", "decline"):
        r = conn.execute("SELECT status, source FROM incidents WHERE account_id = ? AND id > ? ORDER BY id LIMIT 1",
                         (i["account_id"], i["after_id"])).fetchone()
        if r is None:
            return "not found yet: waiting for the robot's next scheduled check", False
        words = {"checking": "DETECTED by the robot's own check; checking", "fixing": "DETECTED; saving one new card",
                 "verifying": "new card saved; a separate check is reading the status",
                 "needs_person": "HANDED TO A PERSON instead of looping → Ops → Problems",
                 "verified": "VERIFIED FIXED: a separate check read “active”", "closed": "closed by a person"}
        return words.get(r["status"], r["status"]), r["status"] in ("verified", "needs_person", "closed")
    if i["kind"] == "unused":
        r = conn.execute("SELECT status FROM auto_cancels WHERE account_id = ? AND id > ? ORDER BY id LIMIT 1",
                         (i["account_id"], i["after_id"])).fetchone()
        s = r["status"] if r else "notified"
        words = {"notified": "notice sent; waiting for it to run out, or for Keep active",
                 "kept": "the member pressed Keep active: nothing cancelled",
                 "cancelling": "notice ran out; cancelling", "verifying": "cancelled; a separate check is reading the provider",
                 "cancelled": "CANCELLED and confirmed by a separate check", "failed": "did not finish → Ops → Problems"}
        return words.get(s, s), s in ("kept", "cancelled", "failed", "skipped")
    j = conn.execute("SELECT status, result, last_error FROM jobs WHERE id = ?", (i["job_id"],)).fetchone()
    h = conn.execute("SELECT h.kind, h.status, r.proposed, r.source FROM handoffs h LEFT JOIN repairs r ON r.handoff_id = h.id"
                     " WHERE h.job_id = ? ORDER BY h.id DESC LIMIT 1", (i["job_id"],)).fetchone()
    if j["status"] == "succeeded":
        return f"done: the provider says “{j['result']}”", True
    if j["status"] == "failed":
        return f"failed: {j['last_error']}", True
    if h and h["status"] == "open" and h["kind"] == "repair":
        return f"DETECTED renamed button; “{h['proposed']}” proposed by the {h['source']}. Approve it → Hand-offs", False
    if h and h["status"] == "open":
        return "DETECTED a CAPTCHA wall; paused. Solve it yourself → Hand-offs (live view)", False
    return {"queued": "queued", "running": "running", "retry_wait": "retrying soon"}.get(j["status"], j["status"]), False


def refresh() -> None:
    """Write a terminal line for every fault whose state changed. Runs every second in the web app."""
    with db.open_db() as conn:
        for i in conn.execute("SELECT * FROM injections WHERE settled = 0").fetchall():
            text, done = state(conn, i)
            if text != i["last_text"]:
                conn.execute("INSERT INTO injection_events (injection_id, text) VALUES (?, ?)", (i["id"], text))
            conn.execute("UPDATE injections SET last_text = ?, settled = ? WHERE id = ?", (text, int(done), i["id"]))


def follow_in_background(stop: threading.Event) -> None:
    while not stop.wait(1):
        try:
            refresh()
        except Exception:
            pass   # the database is busy or not there yet: next second


def events(since: int = 0, limit: int = 300) -> list:
    with db.open_db() as conn:
        return conn.execute(
            "SELECT e.id, e.text, e.created_at, i.label, i.kind, i.id AS injection_id,"
            " CAST((julianday(e.created_at) - julianday(i.created_at)) * 86400 AS INTEGER) AS after_s"
            " FROM injection_events e JOIN injections i ON i.id = e.injection_id WHERE e.id > ?"
            " ORDER BY e.id DESC LIMIT ?", (since, limit)).fetchall()[::-1]


# ---------- the page ----------

def terminal() -> str:
    rows = events()
    if not rows:
        return '<span class="dim">$ waiting for a fault. Tick some above and press Inject.</span>'
    lines = []
    for e in rows:
        hot = any(w in e["text"] for w in ("DETECTED", "HANDED", "VERIFIED", "CANCELLED", "ON"))
        after = f"+{e['after_s']:>3} s" if e["kind"] != "switch" else "     "
        lines.append(f'<span class="dim">{clock(e["created_at"])} {after}</span>  <b>{escape(e["label"])}</b>  '
                     f'<span class="{"hot" if hot else ""}">{escape(e["text"])}</span>')
    return "\n".join(lines)


CSS = """<style>
.term { background:#0f1714; color:#cfe8dd; font:13px/1.6 ui-monospace,Consolas,"Cascadia Mono",monospace; border-radius:10px;
        padding:16px 18px; min-height:220px; max-height:460px; overflow:auto; white-space:pre-wrap; margin:0; }
.term .dim { color:#7f978d; } .term b { color:#fff; font-weight:600; } .term .hot { color:#7ee2b5; font-weight:700; }
.faults { display:grid; gap:10px; } .faults label { display:grid; grid-template-columns:auto 1fr auto; gap:4px 12px;
          align-items:center; background:var(--card); border:2px solid var(--line); border-radius:10px; padding:12px 14px; font-weight:400; }
.faults label:has(input:checked) { border-color:var(--brand); background:var(--soft); }
.faults input[type=checkbox], .sw input { width:18px; height:18px; accent-color:var(--brand); }
.faults .what { font-weight:700; } .faults .why { grid-column:2 / 4; color:var(--muted); font-size:13px; }
.sw td { text-align:center; } .sw td:first-child { text-align:left; }
.cols { display:grid; grid-template-columns:1fr 1fr; gap:22px; align-items:start; } @media (max-width:980px) { .cols { grid-template-columns:1fr; } }
</style>"""


@router.get("/admin", response_class=HTMLResponse)
def admin(msg: str | None = None):
    now = switches()
    rows = []
    for p in PROVIDERS:
        if now[p] is None:
            rows.append(f'<tr><td>{service(p)}</td><td colspan="{len(SWITCHES)}" class="muted">not running</td></tr>')
            continue
        cells = "".join(
            f'<td><input type="checkbox" name="{p}.{w}" aria-label="{name(p)}: {label}"{" checked" if now[p].get(w) else ""}></td>'
            if applies(p, w) else '<td class="muted small">no pages</td>' for w, label in SWITCHES.items())
        rows.append(f"<tr><td>{service(p)}</td>{cells}</tr>")
    head = "".join(f"<th>{label}</th>" for label in SWITCHES.values())
    faults = "".join(
        f'<label><input type="checkbox" name="fault" value="{f}"><span class="what">{title}</span>'
        f'<select name="{f}.provider" aria-label="{title}: where">'
        + "".join(f'<option value="{p}"{" selected" if p == default else ""}>{name(p)}</option>' for p in allowed)
        + f'</select><span class="why">{why}</span></label>'
        for f, (title, why, allowed, default) in FAULTS.items())
    body = f"""{CSS}<h1>Admin</h1>
<p class="sub">Choose what goes wrong at the simulated providers. The robot is never told: the terminal shows it finding each fault by itself.</p>
<div class="cols"><div>
<h2 style="margin-top:0">Inject a fault now</h2>
<form method="post" action="/admin/inject" class="faults">{faults}
<div class="row"><button class="primary">Inject selected</button></div></form>
</div><div>
<h2 style="margin-top:0">How the providers behave</h2>
<p class="muted small">These stay as you set them, for every run, until you change them. New orders and cancels meet them too.</p>
<form method="post" action="/admin/switches"><div class="scroll"><table class="sw"><tr><th>Provider</th>{head}</tr>{"".join(rows)}</table></div>
<div class="row" style="margin-top:12px"><button class="primary">Apply</button></div></form>
<form method="post" action="/admin/clean" style="margin-top:14px"><button class="danger">Clean run: turn every fault off</button></form>
</div></div>
<h2>Terminal</h2>
{live("terminal", terminal(), "pre", "term")}
<p class="muted small">Updates every second. A CAPTCHA and a renamed button wait for you in <a href="/handoffs">Hand-offs</a>;
a refused card waits in <a href="/ops/problems">Problems</a>. Every run is in <a href="/ops/runs">Runs</a>.</p>
<script>  // keep the newest line in view
const term = document.getElementById("terminal"); term.scrollTop = term.scrollHeight;
document.addEventListener("fresh", () => {{ term.scrollTop = term.scrollHeight; }});
</script>"""
    return layout("Admin", body, "/admin", msg)


def back(msg: str) -> RedirectResponse:
    return RedirectResponse(f"/admin?msg={quote(msg)}", status_code=303)


@router.post("/admin/switches")
async def set_switches(request: Request):
    form = await request.form()
    now, changed = switches(), 0
    with db.open_db() as conn:
        for p, current in now.items():
            if current is None:
                continue
            for which in SWITCHES:
                want = f"{p}.{which}" in form
                if applies(p, which) and bool(current.get(which)) != want:
                    set_switch(conn, p, which, want)
                    changed += 1
    return back(f"{changed} change{'s' if changed != 1 else ''} applied." if changed else "Nothing changed.")


@router.post("/admin/inject")
async def inject_form(request: Request):
    form = await request.form()
    picked = form.getlist("fault")
    if not picked:
        return back("Tick at least one fault first.")
    done, problems = [], []
    for f in picked:
        try:
            inject(f, form.get(f"{f}.provider"))
            done.append(FAULTS[f][0])
        except Problem as exc:
            problems.append(f"{FAULTS.get(f, (f,))[0]}: {exc}")
    msg = (f"Injected: {', '.join(done)}. Watch the terminal." if done else "") + \
          (f" Not injected: {'; '.join(problems)}." if problems else "")
    return back(msg.strip())


@router.post("/admin/clean")
def clean_form():
    clean()
    return back("Clean run: every provider behaves again. Faults already injected finish on their own.")


# ---------- the same, for scripts ----------

class Inject(BaseModel):
    fault: str
    provider: str | None = None


@router.post("/admin/api/inject")
def api_inject(body: Inject):
    if body.fault == "clean":
        clean()
        return {"ids": []}
    ids, problems = [], []
    for f in (FAULTS if body.fault == "all" else [body.fault]):
        try:
            ids.append(inject(f, body.provider if body.fault != "all" else None))
        except Problem as exc:
            problems.append(f"{f}: {exc}")
    if problems and not ids:
        raise HTTPException(409, "; ".join(problems))
    return {"ids": ids, "problems": problems}


@router.get("/admin/api/feed")
def api_feed(since: int = 0):
    with db.open_db() as conn:
        open_ids = [r[0] for r in conn.execute("SELECT id FROM injections WHERE settled = 0")]
    return {"events": [dict(e) for e in events(since)], "open": open_ids}
