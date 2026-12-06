"""The control tower web app. Today: the webhook that receives verification codes.
Run: uvicorn act.server:app --port 8000
"""
import json
import logging
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from html import escape

from act import dashboard, db, handoff, inbox, members, ui

log = logging.getLogger("act.inbox")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()  # create tables when the server starts
    yield


app = FastAPI(title="Activation Control Tower", lifespan=lifespan)
app.include_router(dashboard.router)  # "/" dashboard, "/jobs/{id}", "/codes", "/screenshots/..."
app.include_router(members.router)    # "/members" + the buttons that create jobs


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
    items = [[f"#{r['id']}", escape(r["full_name"]), r["provider"], f"CAPTCHA at {r['step']}", ui.pill(r["status"]),
              r["created_at"][11:], took(r),
              f'<a class="btn primary" href="/handoffs/{r["id"]}">Open live view</a>' if r["status"] == "open" else
              f'<a href="/jobs/{r["job_id"]}">job</a>'] for r in rows]
    body = f"""<h1>Hand-off queue</h1>
<p class="sub">Jobs paused at a CAPTCHA, waiting for a person. The robot never reads or solves the challenge.</p>
{ui.table(["#", "member", "provider", "reason", "status", "opened (UTC)", "time to solve", ""], items,
          "no hand-offs yet")}"""
    return ui.layout("Hand-offs", body, active="/handoffs", refresh=3)


@app.get("/handoffs/{handoff_id}", response_class=HTMLResponse)
def live_view(handoff_id: int):
    with db.open_db() as conn:
        h = load_handoff(conn, handoff_id)
    body = f"""<p><a href="/handoffs">&larr; hand-off queue</a></p>
<h1>Live view #{handoff_id}: {h['provider']} CAPTCHA at {h['step']}</h1>
<p class="sub">The robot has stopped with this page open. Click on the picture as if it were the real page.
To type: click the box in the picture first, then use the text box below.</p>
<p><span id="status" class="pill p-amber">Waiting for you</span></p>
<img id="screen" src="/handoffs/{handoff_id}/screen.png" alt="live page"
     style="max-width:100%;border:2px solid #111827;border-radius:8px;cursor:crosshair">
<div class="row" style="margin-top:10px"><input type="text" id="text" placeholder="text to type">
<button class="primary" onclick="sendText()">Send text</button>
<button onclick="sendKey('Enter')">Enter</button><button onclick="sendKey('Backspace')">Backspace</button></div>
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
function sendKey(k) {{ post({{kind: "key", text: k}}); }}
const timer = setInterval(async () => {{
  img.src = "/handoffs/{handoff_id}/screen.png?t=" + Date.now();
  const s = await (await fetch("/handoffs/{handoff_id}/status")).json();
  if (s.status !== "open") {{
    const el = document.getElementById("status");
    el.textContent = s.status === "resolved" ? "Solved. The robot has taken over again." : "This hand-off expired.";
    el.className = "pill " + (s.status === "resolved" ? "p-green" : "p-red");
    clearInterval(timer);
  }}
}}, 1000);
</script>"""
    return ui.layout(f"Live view #{handoff_id}", body, active="/handoffs")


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
        conn.execute("INSERT INTO handoff_events (handoff_id, kind, x, y, text) VALUES (?, ?, ?, ?, ?)",
                     (handoff_id, ev.kind, ev.x, ev.y, ev.text))
    return {"ok": True}
