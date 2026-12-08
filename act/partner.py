"""The "api" adapter: talk to a provider's PARTNER API instead of its website.

No browser, so no CAPTCHA, no page redesigns, and it's fast. This is the long-term fix
for the biggest providers. Safety comes from the Idempotency-Key header: we send the
JOB's key, so a retry of the same job can never create a second account.
"""
import hashlib
import json
import os

import httpx

from act import accounts, db, vault
from act.config import PROVIDERS
from act.flows import PermanentError, TransientError


def _client(provider: str) -> httpx.Client:
    key = os.environ.get(f"PARTNER_API_KEY_{provider.upper()}")
    if not key:
        raise PermanentError(f"PARTNER_API_KEY_{provider.upper()} is not set")
    return httpx.Client(base_url=PROVIDERS[provider]["base_url"] + "/partner/v1",
                        headers={"Authorization": f"Bearer {key}"}, timeout=10)


def _check(resp: httpx.Response) -> dict:
    """Sort HTTP answers into our three kinds of outcome."""
    if resp.status_code >= 500 or resp.status_code == 429:
        raise TransientError(f"partner API {resp.status_code}: try again later")
    if resp.status_code in (401, 402, 403, 404, 409, 422):
        raise PermanentError(f"partner API {resp.status_code}: {resp.text[:200]}")
    return resp.json()


def payment_token(card_json: str) -> str:
    # A real integration gets a token from the payment processor (e.g. Stripe). We fake one.
    # The point: the provider gets a TOKEN, the card number never leaves our vault.
    return "tok_" + hashlib.sha256(card_json.encode()).hexdigest()[:24]


def activate(job, account) -> str:
    with db.open_db() as conn:
        password = vault.get(conn, account["password_secret"])
        card = vault.get(conn, account["card_secret"])
    body = {"email": account["email_alias"], "password": password.reveal(),
            "plan": PROVIDERS[account["provider"]]["api_plan"], "payment_token": payment_token(card.reveal())}
    try:
        with _client(account["provider"]) as client:
            resp = client.post("/accounts", json=body, headers={"Idempotency-Key": job["idempotency_key"]})
            if resp.status_code == 409:  # the account exists (e.g. made earlier in a browser)
                existing = resp.json()["account_id"]
                data = _check(client.get(f"/accounts/{existing}"))
            else:
                data = _check(resp)
    except httpx.TransportError as exc:  # connection refused, timeout, ...
        raise TransientError(f"partner API unreachable: {exc}") from exc
    with db.open_db() as conn:
        conn.execute("UPDATE provider_accounts SET external_id = ? WHERE id = ?",
                     (str(data["account_id"]), account["id"]))
    return data["status"]


def cancel(job, account) -> str:
    if json.loads(job["options"] or "{}").get("retention") == "accept_offer":
        # The partner API has no retention offers. Say so instead of silently cancelling.
        raise PermanentError("partner API cannot accept retention offers; needs the browser flow or a person")
    return call(account, "POST", "/cancel")["status"]


def call(account, method: str, path: str, **kwargs) -> dict:
    if not account["external_id"]:
        raise PermanentError("no partner account id stored; activate first")
    try:
        with _client(account["provider"]) as client:
            return _check(client.request(method, f"/accounts/{account['external_id']}{path}", **kwargs))
    except httpx.TransportError as exc:
        raise TransientError(f"partner API unreachable: {exc}") from exc


def check(job, account) -> str:
    return call(account, "GET", "")["status"]


def fix_payment(job, account) -> str:
    with db.open_db() as conn:
        card = accounts.replace_card(conn, account, job["id"])
    return call(account, "PUT", "/payment", json={"payment_token": payment_token(card)})["status"]


ACTIONS = {"activate": activate, "cancel": cancel, "check": check, "fix_payment": fix_payment}
