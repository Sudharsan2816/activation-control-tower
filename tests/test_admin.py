"""The admin page: faults are injected, and the terminal follows what the robot does about each one.
Run: pytest -q"""
import uuid

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from act import admin, autocancel, db, jobs, runner, server


@pytest.fixture
def provider(monkeypatch):
    """A stand-in for the simulated providers: remembers switches and failed charges."""
    calls = {"settings": {}, "failed": []}

    def call(name, path, body):
        if path == "/admin/api/settings":
            calls["settings"].setdefault(name, {}).update(body)
            return {k: calls["settings"][name].get(k, False) for k in admin.SWITCHES}
        calls["failed"].append(body["email"])
        return {"changed": 1}
    monkeypatch.setattr(admin, "provider_call", call)
    return calls


@pytest.fixture
def client(tmp_path, monkeypatch, provider):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "ct.sqlite3")
    monkeypatch.setenv("VAULT_KEY", Fernet.generate_key().decode())
    with TestClient(server.app) as c:
        c.post("/order", data={"order_id": str(uuid.uuid4()), "name": "Priya", "providers": ["cinebox", "streamly"]})
        for _ in range(2):   # both set-ups end the way the robot would end them
            with db.open_db() as conn:
                job = jobs.claim_next(conn)
                account = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (job["account_id"],)).fetchone()
            runner.finish(job, account, "succeeded", "active")
        yield c


def cinebox() -> int:
    return db.connect().execute("SELECT id FROM provider_accounts WHERE provider = 'cinebox'").fetchone()[0]


def terminal():
    admin.refresh()
    return [f"{e['label']}: {e['text']}" for e in admin.events()]


def test_failed_charge_is_followed_until_verified(client, provider):
    r = client.post("/admin/inject", data={"fault": "payment", "payment.provider": "cinebox"})
    assert "Injected: A monthly charge fails" in r.text
    assert provider["failed"] == [db.connect().execute("SELECT email_alias FROM provider_accounts WHERE provider = 'cinebox'").fetchone()[0]]
    assert "waiting for the robot's next scheduled check" in terminal()[-1]
    with db.open_db() as conn:   # the robot's check found it and verified the fix
        conn.execute("INSERT INTO incidents (account_id, kind, source, status) VALUES (?, 'payment_failed', 'robot', 'verified')", (cinebox(),))
    assert "VERIFIED FIXED" in terminal()[-1]
    assert not client.get("/admin/api/feed").json()["open"]


def test_one_fault_per_account_at_a_time(client):
    admin.inject("payment", "cinebox")
    with pytest.raises(admin.Problem, match="no Cinebox account is free"):
        admin.inject("unused", "cinebox")


def test_unused_service_kept_by_the_member(client):
    admin.inject("unused", "cinebox")
    assert "notice sent" in terminal()[-1]
    with db.open_db() as conn:
        autocancel.keep(conn, cinebox())
    assert "pressed Keep active" in terminal()[-1]


def test_checkboxes_set_the_switches_and_clean_turns_them_off(client, provider):
    client.post("/admin/switches", data={"streamly.captcha_login": "on", "cinebox.decline_cards": "on"})
    assert provider["settings"]["streamly"]["captcha_login"] and provider["settings"]["cinebox"]["decline_cards"]
    assert "Streamly: CAPTCHA at login: ON" in terminal()
    client.post("/admin/clean")
    assert not any(v for s in provider["settings"].values() for v in s.values())
    page = client.get("/admin").text
    assert "Inject selected" in page and "clean run" in page


def test_rename_follows_the_cancel_job(client, provider):
    r = client.post("/admin/api/inject", json={"fault": "rename"})
    assert r.status_code == 200 and provider["settings"]["streamly"]["redesign"]
    assert rows_cancel() == 1
    assert terminal()[-1].endswith("queued")


def rows_cancel():
    return db.connect().execute("SELECT COUNT(*) FROM jobs WHERE action = 'cancel'").fetchone()[0]
