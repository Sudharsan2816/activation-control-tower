"""The web app: member portal, operations console, sandbox, the code webhook and the hand-off live view.
Run: uvicorn act.server:app --port 8000
"""
import json
import logging
import threading
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from html import escape

from act import admin, db, handoff, heal, inbox, member, ops, sandbox, ui

log = logging.getLogger("act.inbox")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()  # create tables when the server starts
    stop = threading.Event()   # the admin terminal: note each injected fault's progress, every second
    threading.Thread(target=admin.follow_in_background, args=(stop,), name="admin-terminal", daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="Activation Control Tower", lifespan=lifespan)
app.include_router(member.router)   # "/" and "/my/{token}": what members see
app.include_router(ops.router)      # "/ops", "/jobs/{id}", "/codes": what the team sees
app.include_router(sandbox.router)  # "/sandbox": plays the simulated providers
app.include_router(admin.router)    # "/admin": tick faults to inject, and a terminal of what the robot finds


@app.post("/webhooks/email")
async def email_webhook(
    request: Request,
    x_provider: str = Header(),      # FastAPI maps x_provider <- 'X-Provider' header
    x_timestamp: str = Header(),
    x_signature: str = Header(),
    x_message_id: str = Header(),
):
    body = await request.body()  # RAW bytes: the seal was made over these exact bytes
    try:
        inbox.verify_signature(x_provider, x_timestamp, x_signature, body)
    except inbox.Rejected as exc:
        log.warning("webhook rejected provider=%s message_id=%s reason=%s", x_provider, x_message_id, exc)
        raise HTTPException(401, str(exc))

    payload = json.loads(body)
    # The headers are signed only indirectly, so make sure they agree with the signed body.
    if payload.get("message_id") != x_message_id or payload.get("provider") != x_provider:
        raise HTTPException(400, "headers do not match body")

    with db.open_db() as conn:
        is_new = inbox.store_code(conn, x_message_id, x_provider, payload["to"], payload["code"])
    log.info("webhook ok provider=%s message_id=%s to=%s duplicate=%s",
             x_provider, x_message_id, payload["to"], not is_new)
    # A duplicate still gets 200: "I have it, stop re-sending". A 4xx/5xx would make the sender retry.
    return {"ok": True, "duplicate": not is_new}


@app.get("/inbox")
def list_inbox():
    """Debug view of the inbox. Codes are masked."""
    with db.open_db() as conn:
        rows = conn.execute("SELECT * FROM verification_codes ORDER BY received_at DESC LIMIT 20").fetchall()
    return [{"message_id": r["message_id"], "provider": r["provider"], "to": r["email_alias"],
             "code": inbox.mask(r["code"]), "received_at": r["received_at"],
             "claimed_by_job": r["claimed_by_job"]} for r in rows]


# ---------- CAPTCHA hand-off: the live view ----------
# (Local demo: no login. A real one needs auth: a support agent, or the member via a signed link.)

class HandoffEvent(BaseModel):
    kind: Literal["click", "type", "key"]
    x: float | None = None
    y: float | None = None
    text: str | None = Field(default=None, max_length=100)


def load_handoff(conn, handoff_id: int):
    row = conn.execute(
        "SELECT h.*, j.trace_id, a.provider FROM handoffs h JOIN jobs j ON j.id = h.job_id"
        " JOIN provider_accounts a ON a.id = j.account_id WHERE h.id = ?", (handoff_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such hand-off")
    return row


@app.get("/handoffs", response_class=HTMLResponse)
def handoff_queue():
    with db.open_db() as conn:
        rows = conn.execute(
            "SELECT h.*, a.provider, m.full_name FROM handoffs h JOIN jobs j ON j.id = h.job_id"
            " JOIN provider_accounts a ON a.id = j.account_id JOIN members m ON m.id = a.member_id"
            " ORDER BY h.id DESC LIMIT 30").fetchall()
    def took(r):
        if r["status"] != "resolved":
            return ""
        with db.open_db() as conn:
            s = conn.execute("SELECT (julianday(?) - julianday(?)) * 86400", (r["resolved_at"], r["created_at"])).fetchone()[0]
        return f"{s:.0f} s"
    items = [[ui.service(r["provider"]), escape(r["full_name"]),
              f"CAPTCHA at {r['step']}" if r["kind"] == "captcha" else f"Renamed button: {escape(r['step'])}",
              ui.pill(r["status"]), ui.clock(r["created_at"]), took(r),
              f'<a class="btn primary" href="/handoffs/{r["id"]}">Open</a>' if r["status"] == "open" else
              f'<a href="/jobs/{r["job_id"]}">See the run</a>'] for r in rows]
    queue = ui.table(["Service", "Member", "Why", "Status", "Opened", "Time taken", ""], items, "No hand-offs yet.")
    body = f"""<h1>Hand-offs</h1>
<p class="sub">Runs waiting for a person: solve a CAPTCHA, or approve a renamed button. The robot never reads or solves a CAPTCHA.</p>
{ui.live("queue", queue)}"""
    return ui.layout("Hand-offs", body, active="/handoffs")


@app.get("/handoffs/{handoff_id}", response_class=HTMLResponse)
def live_view(handoff_id: int):
    with db.open_db() as conn:
        h = load_handoff(conn, handoff_id)
        repair = conn.execute("SELECT * FROM repairs WHERE handoff_id = ?", (handoff_id,)).fetchone()
    if repair:
        return repair_page(h, repair)
    body = f"""<p><a href="/handoffs">All hand-offs</a></p>
<h1>{h['provider'].title()} asks for a person at {h['step']}</h1>
<p class="sub">The robot has stopped with this page open. Click on the picture as if it were the real page.
To type: click the box in the picture first, then type here and press Enter.</p>
<p><span id="status" class="pill amber">Waiting for you</span>
<span id="after" hidden><a class="btn" href="/jobs/{h['job_id']}">Watch the run continue</a></span></p>
<div class="row" style="margin-bottom:10px"><input type="text" id="text" placeholder="text to type">
<button class="primary" onclick="sendText()">Send text</button>
<button onclick="sendKey('Enter')">Enter</button><button onclick="sendKey('Backspace')">Backspace</button></div>
<img id="screen" src="/handoffs/{handoff_id}/screen.png" alt="live page"
     style="max-width:100%;border:2px solid #12211c;border-radius:8px;cursor:crosshair">
<script>
const img = document.getElementById("screen");
function post(ev) {{
  return fetch("/handoffs/{handoff_id}/events", {{method: "POST",
    headers: {{"content-type": "application/json"}}, body: JSON.stringify(ev)}});
}}
img.addEventListener("click", e => {{
  // The picture may be shown smaller than the real page: scale the click back to page pixels.
  const r = img.getBoundingClientRect();
  post({{kind: "click", x: (e.clientX - r.left) * img.naturalWidth / r.width,
                        y: (e.clientY - r.top) * img.naturalHeight / r.height}});
}});
function sendText() {{ const t = document.getElementById("text"); post({{kind: "type", text: t.value}}); t.value = ""; }}
document.getElementById("text").addEventListener("keydown", async e => {{
  if (e.key !== "Enter") return;  // Enter = send the text, then press Enter on the page
  const t = e.target.value; e.target.value = "";
  if (t) await post({{kind: "type", text: t}});
  post({{kind: "key", text: "Enter"}});
}});
function sendKey(k) {{ post({{kind: "key", text: k}}); }}
const timer = setInterval(async () => {{
  img.src = "/handoffs/{handoff_id}/screen.png?t=" + Date.now();
  const s = await (await fetch("/handoffs/{handoff_id}/status")).json();
  if (s.status !== "open") {{
    const el = document.getElementById("status");
    el.textContent = s.status === "resolved" ? "Solved. The robot has taken over again." : "This hand-off expired.";
    el.className = "pill " + (s.status === "resolved" ? "green" : "red");
    document.getElementById("after").hidden = false;
    clearInterval(timer);
  }}
}}, 1000);
</script>"""
    return ui.layout(f"Live view #{handoff_id}", body, active="/handoffs")


def repair_page(h, r) -> str:
    """A proposed repair: what the script expected, what is proposed and why, yes or no."""
    buttons = f"""<div class="row">
<form method="post" action="/handoffs/{h['id']}/decision"><input type="hidden" name="answer" value="approve">
<button class="primary">Approve and continue</button></form>
<form method="post" action="/handoffs/{h['id']}/decision"><input type="hidden" name="answer" value="reject">
<button class="danger">Reject and stop the run</button></form></div>"""
    after = f"""<p>{ui.pill(h['status'])} <a class="btn primary" href="/jobs/{h['job_id']}">Watch the run continue</a></p>"""
    body = f"""<p><a href="/handoffs">All hand-offs</a></p>
<h1>{h['provider'].title()} renamed a button</h1>
<p class="sub">{"Nothing has been clicked. If you approve, the name is saved and later runs use it without asking."
    if h['status'] == 'open' else "A person decided. If it was approved, later runs use the new name without asking."}</p>
<dl class="swap card"><dt>The step must</dt><dd>{escape(r['goal'])}</dd>
<dt>Script expected</dt><dd class="name">{escape(r['scripted'])}</dd>
<dt>Proposed instead</dt><dd class="name">{escape(r['proposed'])}</dd>
<dt>Why</dt><dd>{escape(r['reason'])}</dd>
<dt>Proposed by</dt><dd>{escape(r['source'])}, {escape(r['confidence'])} confidence</dd></dl>
{buttons if h['status'] == 'open' else after}
<h2>The page right now</h2>
<img src="/handoffs/{h['id']}/screen.png" alt="the provider's page" style="max-width:100%;border:1px solid #d9e1dd;border-radius:8px">"""
    return ui.layout(f"Repair #{h['id']}", body, active="/handoffs")


@app.post("/handoffs/{handoff_id}/decision")
def handoff_decision(handoff_id: int, answer: Literal["approve", "reject"] = Form(...)):
    with db.open_db() as conn:
        load_handoff(conn, handoff_id)
        if not heal.decide(conn, handoff_id, answer == "approve"):
            raise HTTPException(409, "this hand-off is not waiting for a decision")
    return RedirectResponse(f"/handoffs/{handoff_id}", status_code=303)


@app.get("/handoffs/{handoff_id}/screen.png")
def live_frame(handoff_id: int):
    path = handoff.frame_path(handoff_id)
    if not path.exists():
        raise HTTPException(404, "no frame yet")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/handoffs/{handoff_id}/status")
def handoff_status(handoff_id: int):
    with db.open_db() as conn:
        h = load_handoff(conn, handoff_id)
    return {"id": h["id"], "status": h["status"], "step": h["step"], "provider": h["provider"]}


@app.post("/handoffs/{handoff_id}/events")
def handoff_event(handoff_id: int, ev: HandoffEvent):
    with db.open_db() as conn:
        h = load_handoff(conn, handoff_id)
        if h["status"] != "open":
            raise HTTPException(409, f"hand-off is {h['status']}")  # no input after it's closed
        if h["kind"] != "captcha":
            raise HTTPException(409, "this hand-off takes a decision, not clicks")
        conn.execute("INSERT INTO handoff_events (handoff_id, kind, x, y, text) VALUES (?, ?, ?, ?, ?)",
                     (handoff_id, ev.kind, ev.x, ev.y, ev.text))
    return {"ok": True}
