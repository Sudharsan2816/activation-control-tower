"""The provider's "email": a verification code sent to the account's address
as an HMAC-signed webhook to the control tower (which plays the alias inbox).
"""
import hashlib
import hmac
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path

import httpx

from providers import store


def sign(secret: bytes, timestamp: str, body: bytes) -> str:
    # Signing timestamp + body means a captured request can't be replayed later
    # with a new timestamp: the receiver rejects old timestamps.
    return hmac.new(secret, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def queue_code(conn: sqlite3.Connection, to_email: str, code: str) -> str:
    """Step 1 (inside the signup transaction): save the email in the outbox."""
    msg_id = "msg_" + uuid.uuid4().hex
    conn.execute("INSERT INTO outbox (id, to_email, code) VALUES (?, ?, ?)", (msg_id, to_email, code))
    return msg_id


def deliver(db_path: Path, provider_key: str, msg_id: str) -> None:
    """Step 2 (after commit): try to POST it. The result is written back to the outbox."""
    with store.open_db(db_path) as conn:
        msg = conn.execute("SELECT * FROM outbox WHERE id = ?", (msg_id,)).fetchone()

    url = os.environ.get("CONTROL_TOWER_WEBHOOK_URL")
    secret = os.environ.get(f"WEBHOOK_SECRET_{provider_key.upper()}")
    error = None
    if not url:
        error = "CONTROL_TOWER_WEBHOOK_URL not set"
    elif not secret:
        error = f"WEBHOOK_SECRET_{provider_key.upper()} not set"
    else:
        payload = {
            "message_id": msg["id"],
            "provider": provider_key,
            "to": msg["to_email"],
            "subject": "Your verification code",
            "code": msg["code"],  # a real email would need parsing; we keep it simple
            "sent_at": msg["created_at"],
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        ts = str(int(time.time()))
        headers = {
            "Content-Type": "application/json",
            "X-Provider": provider_key,
            "X-Message-Id": msg["id"],   # receiver dedupes on this
            "X-Timestamp": ts,
            "X-Signature": "sha256=" + sign(secret.encode(), ts, body),
        }
        try:
            resp = httpx.post(url, content=body, headers=headers, timeout=5)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            error = f"{type(exc).__name__}: {exc}"

    with store.open_db(db_path) as conn:
        conn.execute(
            "UPDATE outbox SET delivered = ?, attempts = attempts + 1, last_error = ? WHERE id = ?",
            (1 if error is None else 0, error, msg_id),
        )
