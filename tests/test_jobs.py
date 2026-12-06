"""Stage 2b checks: idempotent jobs, atomic claim, capped retries, the vault. Run: pytest -q"""
import pytest
from cryptography.fernet import Fernet

from act import accounts, db, jobs, vault


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "ct.sqlite3")
    monkeypatch.setenv("VAULT_KEY", Fernet.generate_key().decode())
    db.init()
    c = db.connect()
    yield c
    c.close()


def make_account(conn) -> int:
    member = accounts.create_member(conn, "M One")
    return accounts.create_provider_account(conn, member, "streamly")


def test_same_request_twice_is_one_job(conn):
    acct = make_account(conn)
    j1, created1 = jobs.create_job(conn, acct, "activate", "order-7")
    j2, created2 = jobs.create_job(conn, acct, "activate", "order-7")  # double click / retried API call
    assert created1 and not created2 and j1["id"] == j2["id"]
    _, created3 = jobs.create_job(conn, acct, "activate", "order-8")   # a genuinely new request
    assert created3


def test_claim_is_exclusive(conn):
    acct = make_account(conn)
    jobs.create_job(conn, acct, "activate")
    first, second = jobs.claim_next(conn), jobs.claim_next(conn)
    assert first["status"] == "running" and first["attempts"] == 1
    assert second is None  # nothing else runnable


def test_retries_are_capped(conn):
    acct = make_account(conn)
    jobs.create_job(conn, acct, "activate")
    statuses = []
    for _ in range(3):
        conn.execute("UPDATE jobs SET next_run_at = datetime('now', '-1 second')")  # skip the wait
        job = jobs.claim_next(conn)
        statuses.append(jobs.schedule_retry(conn, job, "timeout"))
    assert statuses == ["retry_wait", "retry_wait", "failed"]


def test_vault_encrypts_and_never_prints(conn):
    acct = make_account(conn)
    row = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (acct,)).fetchone()
    secret = vault.get(conn, row["password_secret"])
    raw = conn.execute("SELECT ciphertext FROM vault_items WHERE name = ?", (row["password_secret"],)).fetchone()[0]
    assert secret.reveal().encode() not in raw                 # stored encrypted
    assert secret.reveal() not in f"{secret} {secret!r}"       # printing shows the name only
    # asking for the same member's streamly account again returns the same account
    assert accounts.create_provider_account(conn, row["member_id"], "streamly") == acct


def test_provider_limit_is_respected(conn):
    member = accounts.create_member(conn, "M Two")
    a1 = make_account(conn)
    a2 = accounts.create_provider_account(conn, member, "streamly")
    jobs.create_job(conn, a1, "activate")
    jobs.create_job(conn, a2, "activate")
    first = jobs.claim_next(conn, limits={"streamly": 1})
    assert first is not None
    assert jobs.claim_next(conn, limits={"streamly": 1}) is None   # streamly is at its limit
    jobs.mark(conn, first["id"], "succeeded")
    assert jobs.claim_next(conn, limits={"streamly": 1}) is not None  # a slot freed up


def test_cancel_job_keeps_its_options(conn):
    acct = make_account(conn)
    job, _ = jobs.create_job(conn, acct, "cancel", "c1", {"retention": "accept_offer"})
    assert '"accept_offer"' in job["options"]
