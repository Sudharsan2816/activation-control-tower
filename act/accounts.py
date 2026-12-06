"""Create a member and the provider account Bundled will run for them.

Like Bundled: each account gets its own email alias, a generated password,
and its own (fake) virtual card. All secrets go straight into the vault.
"""
import json
import secrets
import sqlite3

from act import vault


def create_member(conn: sqlite3.Connection, full_name: str) -> int:
    return conn.execute("INSERT INTO members (full_name) VALUES (?)", (full_name,)).lastrowid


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
    # A fake "virtual card" (Bundled would issue a real one per service with Stripe Issuing).
    card = {"number": "4000" + "".join(secrets.choice("0123456789") for _ in range(12)),
            "expiry": "12/29", "cvc": f"{secrets.randbelow(1000):03d}", "name": f"Member {member_id}"}
    vault.put(conn, card_name, json.dumps(card))
    conn.execute("UPDATE provider_accounts SET password_secret = ?, card_secret = ? WHERE id = ?",
                 (password_name, card_name, account_id))
    return account_id
