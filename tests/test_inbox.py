"""Stage 2a checks: the signed verification-code webhook. Run: pytest -q"""
import json
import time

import pytest
from fastapi.testclient import TestClient

from act import db, inbox, server
from providers.mailer import sign  # the SAME signing code the providers use

SECRET = "test-secret"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "ct.sqlite3")
    monkeypatch.setenv("WEBHOOK_SECRET_STREAMLY", SECRET)
    with TestClient(server.app) as c:  # 'with' runs the lifespan, which creates the tables
        yield c


def send(c, message_id="msg_1", code="482913", to="m1.streamly@alias.test",
         secret=SECRET, ts=None):
    body = json.dumps({"message_id": message_id, "provider": "streamly", "to": to,
                       "code": code}).encode()
    ts = ts or str(int(time.time()))
    return c.post("/webhooks/email", content=body, headers={
        "Content-Type": "application/json", "X-Provider": "streamly", "X-Message-Id": message_id,
        "X-Timestamp": ts, "X-Signature": "sha256=" + sign(secret.encode(), ts, body)})


def count_codes():
    with db.open_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM verification_codes").fetchone()[0]


def test_valid_webhook_is_stored_once(client):
    assert send(client).json() == {"ok": True, "duplicate": False}
    assert send(client).json() == {"ok": True, "duplicate": True}   # provider retried
    assert count_codes() == 1
    assert client.get("/inbox").json()[0]["code"] == "48****"       # masked


def test_wrong_secret_is_rejected(client):
    r = send(client, secret="attacker-guess")
    assert r.status_code == 401 and count_codes() == 0


def test_old_timestamp_is_rejected(client):
    r = send(client, ts=str(int(time.time()) - 3600))   # a request recorded an hour ago
    assert r.status_code == 401 and r.json()["detail"] == "stale timestamp"


def _make_jobs(conn, n):
    conn.execute("INSERT INTO members (id, full_name) VALUES (1, 'M One')")
    conn.execute("INSERT INTO provider_accounts (id, member_id, provider, email_alias, password_secret,"
                 " card_secret) VALUES (1, 1, 'streamly', 'm1.streamly@alias.test', 'p', 'c')")
    for i in range(n):
        conn.execute("INSERT INTO jobs (id, idempotency_key, account_id, action, trace_id)"
                     " VALUES (?, ?, 1, 'activate', 't')", (f"job{i}", f"k{i}"))


def test_a_code_is_claimed_by_exactly_one_job(client):
    with db.open_db() as conn:
        _make_jobs(conn, 2)
    send(client)
    with db.open_db() as conn:
        first = inbox.claim_code(conn, "job0", "m1.streamly@alias.test", "2000-01-01")
        second = inbox.claim_code(conn, "job1", "m1.streamly@alias.test", "2000-01-01")
    assert first == "482913" and second is None


def test_screenshot_route_refuses_path_tricks(client):
    assert client.get("/screenshots/..%2F..%2Fdev.env/01-x.png").status_code in (400, 404)
    assert client.get("/screenshots/00000000-0000-0000-0000-000000000000/../../x.png").status_code in (400, 404)
    assert client.get("/").status_code == 200   # the dashboard renders on an empty database


def test_ui_pages_render_and_buttons_are_idempotent(client, monkeypatch):
    from cryptography.fernet import Fernet
    monkeypatch.setenv("VAULT_KEY", Fernet.generate_key().decode())
    for path in ("/", "/members", "/handoffs", "/codes"):
        assert client.get(path).status_code == 200
    client.post("/ui/members", data={"name": "Priya", "providers": ["streamly"]})
    first = client.post("/ui/accounts/1/activate")
    second = client.post("/ui/accounts/1/activate")       # a double click
    assert "queued" in first.text and "already exists" in second.text
    with db.open_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
