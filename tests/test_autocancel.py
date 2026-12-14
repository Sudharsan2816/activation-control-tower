"""Automatic cancellation: a notice first, the member can keep it, and 'cancelled' only after a separate check.
Run: pytest -q"""
import uuid

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from act import autocancel, db, jobs, runner, server

REASON = "it hasn’t been used for 45 days"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "ct.sqlite3")
    monkeypatch.setenv("VAULT_KEY", Fernet.generate_key().decode())
    with TestClient(server.app) as c:
        yield c


def rows(sql, *args):
    with db.open_db() as conn:
        return conn.execute(sql, args).fetchall()


def play(outcome, result=None, error=None):
    """Take the next job and end it the way the robot would. Returns its action."""
    with db.open_db() as conn:
        job = jobs.claim_next(conn)
        account = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (job["account_id"],)).fetchone()
    runner.finish(job, account, outcome, result, error)
    return job["action"]


@pytest.fixture
def token(client):
    r = client.post("/order", data={"order_id": str(uuid.uuid4()), "name": "Priya", "providers": ["cinebox"]})
    assert play("succeeded", "active") == "activate"
    return r.url.path.rsplit("/", 1)[-1]


def plan(notice_s=-1):
    """notice_s=-1: the notice has already ended, so start_due acts on it at once."""
    with db.open_db() as conn:
        return autocancel.plan(conn, 1, REASON, "test", notice_s)


def start_due():
    with db.open_db() as conn:
        return autocancel.start_due(conn)


def status():
    return rows("SELECT status FROM auto_cancels ORDER BY id DESC LIMIT 1")[0]["status"]


def test_cancelled_only_after_a_separate_check_reads_it(token):
    plan()
    assert start_due() == 1 and status() == "cancelling"
    assert play("succeeded", "cancelled") == "cancel"
    assert status() == "verifying"                         # the cancel job's own word is not enough
    assert play("succeeded", "cancelled") == "check"
    assert status() == "cancelled"
    c = rows("SELECT * FROM auto_cancels")[0]
    assert c["job_id"] != c["check_job_id"]                 # two different jobs
    log = [r["text"] for r in rows("SELECT text FROM auto_cancel_events ORDER BY id")]
    assert log[0].startswith("Notice sent") and "separate check" in log[2] and "page says the account is cancelled" in log[3]


def test_nothing_is_cancelled_before_the_notice_ends(token):
    plan(notice_s=3600)
    assert start_due() == 0
    assert rows("SELECT * FROM jobs WHERE action = 'cancel'") == []


def test_keep_active_stops_it_and_it_is_never_planned_again(client, token):
    plan(notice_s=3600)
    page = client.get(f"/my/{token}").text
    assert "Keep active" in page and "We plan to cancel Cinebox" in page
    r = client.post(f"/my/{token}/1/keep")
    assert "Kept" in r.text and status() == "kept"
    assert start_due() == 0 and rows("SELECT * FROM jobs WHERE action = 'cancel'") == []
    with pytest.raises(ValueError, match="Keep active"):
        plan()


def test_keep_after_the_cancel_started_is_refused(client, token):
    plan()
    start_due()
    r = client.post(f"/my/{token}/1/keep")
    assert "Too late" in r.text and status() == "cancelling"


def test_another_member_cannot_press_keep(client, token):
    plan(notice_s=3600)
    assert client.post("/my/not-the-token/1/keep").status_code == 404
    assert status() == "notified"


def test_provider_still_active_after_cancel_goes_to_a_person(token):
    plan()
    start_due()
    play("succeeded", "cancelled")
    play("succeeded", "active")                             # the separate check disagrees
    assert status() == "failed"
    problem = rows("SELECT * FROM incidents")[0]
    assert problem["kind"] == "cancel_failed" and problem["status"] == "needs_person"
    assert rows("SELECT status FROM provider_accounts")[0]["status"] == "active"   # never shown as cancelled


def test_failed_cancel_job_goes_to_a_person(token):
    plan()
    start_due()
    play("failed", error="renamed button rejected")
    assert status() == "failed"
    assert rows("SELECT status FROM incidents")[0]["status"] == "needs_person"


def test_a_problem_during_the_notice_skips_it(token):
    plan()
    with db.open_db() as conn:
        conn.execute("UPDATE provider_accounts SET status = 'payment_failed'")
    assert start_due() == 0 and status() == "skipped"
    assert "not active" in rows("SELECT text FROM auto_cancel_events ORDER BY id DESC LIMIT 1")[0]["text"]


def test_one_open_plan_per_service(token):
    plan(notice_s=3600)
    with pytest.raises(ValueError, match="already planned"):
        plan(notice_s=3600)


def test_not_planned_for_a_service_that_is_not_active(client):
    client.post("/order", data={"order_id": str(uuid.uuid4()), "name": "Ana", "providers": ["cinebox"]})
    with pytest.raises(ValueError, match="not active"):
        plan()                                              # still being set up


def test_sandbox_button_starts_a_notice_not_a_cancel(client, token):
    r = client.post("/sandbox/mark-unused", data={"account_id": 1})
    assert "unless they keep it" in r.text and status() == "notified"
    assert rows("SELECT * FROM jobs WHERE action = 'cancel'") == []
    assert "Automatic cancellations" in client.get("/ops").text


def test_sandbox_names_the_member_and_keeps_the_service_selected(client, token):
    r = client.post("/sandbox/mark-unused", data={"account_id": 1})
    assert "Priya’s Cinebox: Priya has been told" in r.text
    assert '<option value="1" selected>' in r.text   # the next step needs no re-picking
    r = client.post("/sandbox/mark-unused", data={"account_id": 1})
    assert "Priya’s Cinebox: " in r.text and "already planned" in r.text


def test_members_page_shows_a_setup_in_progress_not_not_set_up(client):
    client.post("/order", data={"order_id": str(uuid.uuid4()), "name": "Priya", "providers": ["cinebox"]})
    page = client.get("/ops/members").text
    assert "Queued" in page and "Not set up" not in page
