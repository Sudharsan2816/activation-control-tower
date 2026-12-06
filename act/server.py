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

from act import dashboard, db, handoff, inbox

log = logging.getLogger("act.inbox")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()  # create tables when the server starts
    yield


app = FastAPI(title="Activation Control Tower", lifespan=lifespan)
app.include_router(dashboard.router)  # "/" dashboard, "/jobs/{id}" trace, "/screenshots/..."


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
            "SELECT h.*, a.provider FROM handoffs h JOIN jobs j ON j.id = h.job_id"
            " JOIN provider_accounts a ON a.id = j.account_id ORDER BY h.id DESC LIMIT 30").fetchall()
    items = "".join(
        f"<tr><td>{r['id']}</td><td>{r['provider']}</td><td>{r['step']}</td><td>{r['status']}</td>"
        f"<td>{r['created_at']}</td><td>{r['resolved_at'] or ''}</td>"
        f"<td>{'<a href=/handoffs/%d>open live view</a>' % r['id'] if r['status'] == 'open' else ''}</td></tr>"
        for r in rows)
    return f"""<!doctype html><meta charset=utf-8><title>Hand-off queue</title>
<meta http-equiv="refresh" content="3">
<style>body{{font-family:system-ui;margin:30px}} td,th{{border:1px solid #ccc;padding:4px 8px}}</style>
<h1>Hand-off queue</h1><p>Jobs waiting for a person. Refreshes every 3 s.</p>
<table><tr><th>#</th><th>provider</th><th>step</th><th>status</th><th>opened</th><th>closed</th><th></th></tr>
{items}</table>"""


@app.get("/handoffs/{handoff_id}", response_class=HTMLResponse)
def live_view(handoff_id: int):
    with db.open_db() as conn:
        h = load_handoff(conn, handoff_id)
    return f"""<!doctype html><meta charset=utf-8><title>Live view #{handoff_id}</title>
<style>body{{font-family:system-ui;margin:30px}} img{{max-width:100%;border:2px solid #444;cursor:crosshair}}
 button,input{{font-size:16px;padding:6px;margin:6px 6px 0 0}} #status{{font-weight:bold}}</style>
<h1>Hand-off #{handoff_id}: {h['provider']} CAPTCHA at {h['step']}</h1>
<p>The robot has stopped. Click on the page image below as if it were the real page.
To type: click the box in the image first, then use the text box here.</p>
<p id="status">Waiting for you...</p>
<img id="screen" src="/handoffs/{handoff_id}/screen.png" alt="live page">
<div><input id="text" placeholder="text to type"><button onclick="sendText()">Send text</button>
<button onclick="sendKey('Enter')">Enter</button><button onclick="sendKey('Backspace')">Backspace</button></div>
<script>
const img = document.getElementById("screen");
function post(ev) {{
  return fetch("/handoffs/{handoff_id}/events", {{method: "POST",
    headers: {{"content-type": "application/json"}}, body: JSON.stringify(ev)}});
}}
img.addEventListener("click", e => {{
  // The image may be shown smaller than the real page: scale the click back to page pixels.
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
    document.getElementById("status").textContent =
      s.status === "resolved" ? "Solved. The robot has taken over again." : "This hand-off expired.";
    clearInterval(timer);
  }}
}}, 1000);
</script>"""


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
