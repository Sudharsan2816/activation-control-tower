"""Problems and orders: when may we say "fixed", what may the robot do alone, who can see what. Run: pytest -q"""
import sqlite3
import uuid

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from act import accounts, care, db, jobs, runner, server, vault


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "ct.sqlite3")
    monkeypatch.setenv("VAULT_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with TestClient(server.app) as c:
        yield c


def order(client, name="Priya", providers=("cinebox",), order_id=None):
    r = client.post("/order", data={"order_id": order_id or str(uuid.uuid4()), "name": name, "providers": list(providers)})
    assert r.status_code == 200
    return r.url.path.rsplit("/", 1)[-1]  # the portal token


def rows(sql, *args):
    with db.open_db() as conn:
        return conn.execute(sql, args).fetchall()


def play(outcome, result=None, error=None):
    """Take the next job and end it the way the robot would."""
    with db.open_db() as conn:
        job = jobs.claim_next(conn)
        account = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (job["account_id"],)).fetchone()
    runner.finish(job, account, outcome, result, error)
    return job["action"]


def problem():
    return rows("SELECT * FROM incidents ORDER BY id DESC LIMIT 1")[0]


@pytest.fixture
def token(client):
    t = order(client)
    assert play("succeeded", "active") == "activate"
    return t


def test_double_click_is_one_order(client):
    oid = str(uuid.uuid4())
    assert order(client, order_id=oid) == order(client, order_id=oid)
    assert len(rows("SELECT * FROM members")) == len(rows("SELECT * FROM jobs")) == 1


def test_failed_payment_is_verified_only_by_a_separate_check(client, token):
    with db.open_db() as conn:
        assert care.schedule_checks(conn, every_s=-1) == 1
    assert play("succeeded", "payment_failed") == "check"
    assert problem()["status"] == "fixing" and problem()["source"] == "robot"
    assert play("succeeded", "active") == "fix_payment"
    assert problem()["status"] == "verifying"            # the repair says it worked: not enough
    assert play("succeeded", "active") == "check"
    assert problem()["status"] == "verified"


def test_robot_replaces_a_card_once_then_asks_a_person(client, token):
    with db.open_db() as conn:
        jobs.request(conn, 1, "check")
    play("succeeded", "payment_failed"); play("succeeded", "active")
    assert play("succeeded", "payment_failed") == "check"  # "fixed", but the provider disagrees
    assert problem()["status"] == "needs_person"
    assert not rows("SELECT 1 FROM jobs WHERE status = 'queued'")


def test_complaint_about_a_healthy_account_goes_to_a_person_and_hides_numbers(client, token):
    client.post(f"/my/{token}/1/report", data={"message": "odd picture, card 4111 1111 1111 1111, me@x.com"})
    play("succeeded", "active")
    assert problem()["status"] == "needs_person"
    text = " ".join(r["text"] for r in rows("SELECT text FROM incident_events"))
    assert "4111" not in text and "me@x.com" not in text
    r = client.post(f"/ops/problems/{problem()['id']}/close", data={"note": "Known issue"})
    assert "Closed by a person" in r.text and problem()["status"] == "closed"


def test_a_message_never_cancels(client, token):
    client.post(f"/my/{token}/1/report", data={"message": "cancel this now"})
    assert problem()["category"] == "cancel"
    assert not rows("SELECT 1 FROM jobs WHERE action = 'cancel'")


def test_no_failure_is_silent(client):
    order(client)
    play("failed", error="boom")
    assert (problem()["kind"], problem()["status"]) == ("activate_failed", "needs_person")


def test_vanished_account_is_not_bought_again(client, token):
    with db.open_db() as conn:
        jobs.request(conn, 1, "check")
    play("succeeded", "cancelled")
    assert (problem()["kind"], problem()["status"]) == ("access_lost", "needs_person")
    assert not rows("SELECT 1 FROM jobs WHERE status = 'queued'")


def test_members_only_reach_their_own_accounts(client, token):
    other = order(client, "Arun")
    assert client.post(f"/my/{token}/1/password").status_code == 200
    for path in ("password", "cancel", "report"):
        assert client.post(f"/my/{other}/1/{path}", data={"message": "x"}).status_code == 404
    assert client.get("/my/guess").status_code == 404


def test_one_job_at_a_time_per_account(client, token):
    with db.open_db() as conn:
        jobs.request(conn, 1, "check"); jobs.request(conn, 1, "cancel")
    with db.open_db() as conn:
        assert jobs.claim_next(conn) is not None
    with db.open_db() as conn:
        assert jobs.claim_next(conn) is None


def test_retry_of_a_repair_reuses_its_card(client, token):
    with db.open_db() as conn:
        a = conn.execute("SELECT * FROM provider_accounts").fetchone()
        old = vault.get(conn, a["card_secret"]).reveal()
        first = accounts.replace_card(conn, a, "job-1")
        assert first != old and accounts.replace_card(conn, a, "job-1") == first
        assert accounts.replace_card(conn, a, "job-2") != first


def test_database_from_before_checks_existed_is_upgraded(tmp_path):
    path = tmp_path / "old.sqlite3"
    old = db.SCHEMA.replace("  action          TEXT NOT NULL,  ", "  action          TEXT NOT NULL CHECK (action IN ('activate', 'cancel')),  ")
    assert old != db.SCHEMA
    old = old.replace("'pending_approval', ", "")
    conn = sqlite3.connect(path)
    conn.executescript(old)
    conn.executescript("""INSERT INTO members (full_name) VALUES ('M');
        INSERT INTO provider_accounts (member_id, provider, email_alias, password_secret, card_secret) VALUES (1, 'streamly', 'a', 'p', 'c');
        INSERT INTO jobs (id, idempotency_key, account_id, action, trace_id) VALUES ('j', 'k', 1, 'activate', 't');
        INSERT INTO job_steps (job_id, step, status) VALUES ('j', 's', 'ok');""")
    conn.close()
    db.init(path); db.init(path)  # twice: the second run must change nothing
    with db.open_db(path) as conn:
        jobs.create_job(conn, 1, "check")
        jobs.create_job(conn, 1, "activate", "mcp", status="pending_approval")
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 3
        assert conn.execute("SELECT token FROM members").fetchone()[0]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_database_already_rebuilt_once_is_upgraded_again(tmp_path):
    """After a rename SQLite stores CREATE TABLE "jobs" with quotes: the second rebuild must cope."""
    path = tmp_path / "once.sqlite3"
    db.init(path)
    conn = sqlite3.connect(path)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'jobs'").fetchone()[0].replace("'pending_approval', ", "")
    conn.executescript("DROP TABLE jobs;" + sql.replace("CREATE TABLE jobs", "CREATE TABLE j2").replace('CREATE TABLE "jobs"', "CREATE TABLE j2")
                       + ";ALTER TABLE j2 RENAME TO jobs;")
    assert 'CREATE TABLE "jobs"' in conn.execute("SELECT sql FROM sqlite_master WHERE name = 'jobs'").fetchone()[0]
    conn.close()
    db.init(path)
    with db.open_db(path) as conn:
        assert "pending_approval" in conn.execute("SELECT sql FROM sqlite_master WHERE name = 'jobs'").fetchone()[0]
