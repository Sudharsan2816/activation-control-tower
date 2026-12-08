"""A provider's partner API: create/cancel accounts with no browser and no CAPTCHA.

This is the long-term fix for Bundled's CAPTCHA problem on the biggest providers.
Safe to retry: every create needs an Idempotency-Key header (like Stripe's API).
"""
import hashlib
import hmac
import json
import os
import sqlite3
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field

from providers import store
from providers.config import ProviderConfig


class CreateAccount(BaseModel):
    email: str = Field(min_length=3)
    password: str = Field(min_length=8)
    plan: str
    payment_token: str = Field(pattern=r"^tok_[A-Za-z0-9]+$")  # a token, never a card number


class NewPayment(BaseModel):
    payment_token: str = Field(pattern=r"^tok_[A-Za-z0-9]+$")


def make_router(cfg: ProviderConfig, db_path: Path) -> APIRouter:
    router = APIRouter(prefix="/partner/v1")

    def require_key(authorization: str | None = Header(None)) -> None:
        expected = os.environ.get(f"PARTNER_API_KEY_{cfg.key.upper()}")
        if not expected:
            raise HTTPException(503, "partner API key not configured")
        if authorization is None or not hmac.compare_digest(authorization, f"Bearer {expected}"):
            raise HTTPException(401, "invalid partner key")

    @router.post("/accounts", status_code=201, dependencies=[Depends(require_key)])
    def create_account(body: CreateAccount, response: Response, idempotency_key: str = Header(...)):
        # Header(...) on 'idempotency_key' reads the 'Idempotency-Key' header; missing -> 422.
        if body.plan not in cfg.plans:
            raise HTTPException(422, "unknown plan")
        request_hash = hashlib.sha256(body.model_dump_json(exclude={"password"}).encode()).hexdigest()

        with store.open_db(db_path) as conn:
            try:
                # Claim the key FIRST. A concurrent duplicate waits on SQLite's write
                # lock, then fails here with IntegrityError and gets the saved answer.
                conn.execute("INSERT INTO partner_requests (idempotency_key, request_hash) VALUES (?, ?)",
                             (idempotency_key, request_hash))
            except sqlite3.IntegrityError:
                prev = conn.execute("SELECT * FROM partner_requests WHERE idempotency_key = ?",
                                    (idempotency_key,)).fetchone()
                if prev["request_hash"] != request_hash:
                    raise HTTPException(422, "Idempotency-Key was already used with a different request")
                response.status_code = prev["status_code"]
                response.headers["Idempotent-Replayed"] = "true"
                return json.loads(prev["response_json"])

            existing = conn.execute("SELECT id FROM accounts WHERE email = ?",
                                    (body.email.lower(),)).fetchone()
            if existing:
                status, result = 409, {"error": "account_exists", "account_id": existing["id"]}
            else:
                cur = conn.execute(
                    "INSERT INTO accounts (email, password_hash, status, plan, payment_ref, created_via)"
                    " VALUES (?, ?, 'active', ?, ?, 'partner_api')",
                    (body.email.lower(), store.hash_password(body.password), body.plan, body.payment_token),
                )
                status, result = 201, {"account_id": cur.lastrowid, "status": "active", "plan": body.plan}
            conn.execute("UPDATE partner_requests SET status_code = ?, response_json = ? WHERE idempotency_key = ?",
                         (status, json.dumps(result), idempotency_key))
        response.status_code = status
        return result

    def load(conn, account_id: int):
        row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "account not found")
        return row

    @router.get("/accounts/{account_id}", dependencies=[Depends(require_key)])
    def get_account(account_id: int):
        with store.open_db(db_path) as conn:
            a = load(conn, account_id)
        return {"account_id": a["id"], "email": a["email"], "status": a["status"], "plan": a["plan"]}

    @router.put("/accounts/{account_id}/payment", dependencies=[Depends(require_key)])
    def replace_payment(account_id: int, body: NewPayment):
        with store.open_db(db_path) as conn:
            a = load(conn, account_id)
            if a["status"] not in ("active", "payment_failed"):
                raise HTTPException(409, f"account is {a['status']}")
            if store.get_setting(conn, "decline_cards"):
                raise HTTPException(402, "card declined")
            conn.execute("UPDATE accounts SET status = 'active', payment_ref = ? WHERE id = ?",
                         (body.payment_token, account_id))
        return {"account_id": account_id, "status": "active"}

    @router.post("/accounts/{account_id}/cancel", dependencies=[Depends(require_key)])
    def cancel_account(account_id: int):
        # Naturally idempotent: cancelling a cancelled account just says "cancelled".
        with store.open_db(db_path) as conn:
            load(conn, account_id)
            conn.execute("UPDATE accounts SET status = 'cancelled' WHERE id = ?", (account_id,))
        return {"account_id": account_id, "status": "cancelled"}

    return router
