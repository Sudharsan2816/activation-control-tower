"""The control tower web app. Today: the webhook that receives verification codes.
Run: uvicorn act.server:app --port 8000
"""
import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request

from act import db, inbox

log = logging.getLogger("act.inbox")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()  # create tables when the server starts
    yield


app = FastAPI(title="Activation Control Tower", lifespan=lifespan)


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
