"""The vault: passwords and card details, encrypted, looked up by NAME.

Everything else in the system (jobs, logs, screenshots, an LLM later) only ever
sees the name, e.g. 'pa/3/password'. The value is decrypted at the last moment,
inside the browser step that types it.

Key: VAULT_KEY in dev.env. Make one with:
  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
(In production the key lives in a cloud KMS / secrets manager, not in a file.)
"""
import os
import sqlite3

from cryptography.fernet import Fernet


class Secret:
    """Holds a secret value but never prints it."""

    def __init__(self, name: str, value: str):
        self.name = name
        self._value = value

    def reveal(self) -> str:  # the ONLY way to read it, easy to search for in a review
        return self._value

    def __repr__(self) -> str:
        return f"<Secret {self.name}>"

    __str__ = __repr__  # print(secret) or f"{secret}" in a log shows the name only


def _fernet() -> Fernet:
    key = os.environ.get("VAULT_KEY")
    if not key:
        raise RuntimeError("VAULT_KEY is not set (see dev.env.example)")
    return Fernet(key.encode())


def put(conn: sqlite3.Connection, name: str, value: str) -> None:
    token = _fernet().encrypt(value.encode())  # AES + HMAC; the DB only holds ciphertext
    conn.execute("INSERT OR REPLACE INTO vault_items (name, ciphertext) VALUES (?, ?)", (name, token))


def get(conn: sqlite3.Connection, name: str) -> Secret:
    row = conn.execute("SELECT ciphertext FROM vault_items WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise KeyError(f"no vault item named {name}")
    return Secret(name, _fernet().decrypt(row["ciphertext"]).decode())
