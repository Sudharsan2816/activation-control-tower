"""Create a member and the provider account Bundled will run for them.

Like Bundled: each account gets its own email alias, a generated password,
and its own (fake) virtual card. All secrets go straight into the vault.
"""
import json
import secrets
import sqlite3

from act import jobs, vault


def create_member(conn: sqlite3.Connection, full_name: str) -> int:
    return conn.execute("INSERT INTO members (full_name, token) VALUES (?, ?)",
                        (full_name, secrets.token_urlsafe(16))).lastrowid


def new_card(member_id: int, issued_for: str) -> str:
    """A fake "virtual card" (a real one would come from a card issuer, one per service)."""
    return json.dumps({"number": "4000" + "".join(secrets.choice("0123456789") for _ in range(12)),
                       "expiry": "12/29", "cvc": f"{secrets.randbelow(1000):03d}", "name": f"Member {member_id}",
                       "issued_for": issued_for})


def replace_card(conn: sqlite3.Connection, account, job_id: str) -> str:
    """Issue a new card for this repair job. A retry of the same job gets the same card, not a third one."""
    card = vault.get(conn, account["card_secret"]).reveal()
    if json.loads(card).get("issued_for") != job_id:
        card = new_card(account["member_id"], job_id)
        vault.put(conn, account["card_secret"], card)
    return card


def place_order(conn: sqlite3.Connection, order_id: str, full_name: str, providers: list[str]) -> tuple[str, bool]:
    """Member + accounts + one activation job per service, all or nothing. Returns (portal token, created)."""
    conn.execute("BEGIN IMMEDIATE")  # take the write lock first, so a double click waits here
    known = conn.execute("SELECT m.token FROM orders o JOIN members m ON m.id = o.member_id WHERE o.id = ?",
                         (order_id,)).fetchone()
    if known:
        return known["token"], False
    member_id = create_member(conn, full_name)
    conn.execute("INSERT INTO orders (id, member_id) VALUES (?, ?)", (order_id, member_id))
    for provider in providers:
        jobs.create_job(conn, create_provider_account(conn, member_id, provider), "activate", order_id)
    return conn.execute("SELECT token FROM members WHERE id = ?", (member_id,)).fetchone()["token"], True


def create_provider_account(conn: sqlite3.Connection, member_id: int, provider: str) -> int:
    existing = conn.execute("SELECT id FROM provider_accounts WHERE member_id = ? AND provider = ?",
                            (member_id, provider)).fetchone()
    if existing:
        return existing["id"]  # one account per (member, provider): asking twice is safe
    alias = f"m{member_id}.{provider}.{secrets.token_hex(3)}@alias.test"
    account_id = conn.execute(
        "INSERT INTO provider_accounts (member_id, provider, email_alias, password_secret, card_secret)"
        " VALUES (?, ?, ?, '', '')", (member_id, provider, alias)).lastrowid
    password_name, card_name = f"pa/{account_id}/password", f"pa/{account_id}/card"
    vault.put(conn, password_name, secrets.token_urlsafe(18))
    vault.put(conn, card_name, new_card(member_id, "activation"))
    conn.execute("UPDATE provider_accounts SET password_secret = ?, card_secret = ? WHERE id = ?",
                 (password_name, card_name, account_id))
    return account_id
