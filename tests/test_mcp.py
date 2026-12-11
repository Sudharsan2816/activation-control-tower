"""The MCP server: what an AI client can see and do. The tools are called as plain functions. Run: pytest -q"""
import json
import sqlite3

import pytest
from cryptography.fernet import Fernet
from mcp.server.mcpserver.exceptions import ToolError

from act import accounts, cli, db, jobs, mcp_server, vault


@pytest.fixture
def account(tmp_path, monkeypatch) -> int:
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "ct.sqlite3")
    monkeypatch.setenv("VAULT_KEY", Fernet.generate_key().decode())
    db.init()
    with db.open_db() as conn:
        return accounts.create_provider_account(conn, accounts.create_member(conn, "Priya"), "streamly")


def pending(account_id: int) -> str:
    with db.open_db() as conn:
        return jobs.create_job(conn, account_id, "activate", status="pending_approval")[0]["id"]


def claim():
    with db.open_db() as conn:
        return jobs.claim_next(conn)


def approve(monkeypatch, job_id: str) -> None:
    monkeypatch.setattr("sys.argv", ["act.cli", "approve", job_id])
    cli.main()


def test_runner_takes_the_job_only_after_approval(account, monkeypatch):
    job_id = pending(account)
    assert claim() is None
    approve(monkeypatch, job_id)
    assert claim()["id"] == job_id
    with db.open_db() as conn:
        step = conn.execute("SELECT * FROM job_steps WHERE job_id = ?", (job_id,)).fetchone()
    assert step["step"] == "approved" and step["detail"].startswith("approved by ") and step["finished_at"]


def test_only_a_pending_job_can_be_approved(account, monkeypatch):
    job_id = pending(account)
    approve(monkeypatch, job_id)
    with pytest.raises(SystemExit, match="job is 'queued'"):
        approve(monkeypatch, job_id)
    with pytest.raises(SystemExit, match="no job"):
        approve(monkeypatch, "nope")


def test_list_jobs_filters_and_caps(account):
    with db.open_db() as conn:
        for n in range(60):
            jobs.create_job(conn, account, "check", str(n))
    job_id = pending(account)
    assert len(mcp_server.list_jobs(limit=1000)) == 50
    assert len(mcp_server.list_jobs(limit=-1)) == 1        # in SQLite, LIMIT -1 would mean no limit
    assert [j["job_id"] for j in mcp_server.list_jobs(status="pending_approval")] == [job_id]


def test_read_connection_cannot_write(account):
    with mcp_server.read_only() as conn, pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("UPDATE jobs SET status = 'queued'")


def test_get_job_returns_steps_in_order(account):
    job_id = pending(account)
    with db.open_db() as conn:
        for name in ("open_signup", "submit_signup"):
            jobs.finish_step(conn, jobs.start_step(conn, job_id, name), "ok")
    job = mcp_server.get_job(job_id)
    assert job["status"] == "pending_approval" and [s["step"] for s in job["steps"]] == ["open_signup", "submit_signup"]
    with pytest.raises(ToolError, match="Use list_jobs"):
        mcp_server.get_job("nope")


def test_no_secret_in_read_tools(account):
    job_id = pending(account)
    with db.open_db() as conn:
        a = conn.execute("SELECT a.*, m.token FROM provider_accounts a JOIN members m ON m.id = a.member_id").fetchone()
        card = json.loads(vault.get(conn, a["card_secret"]).reveal())
        hidden = [a["email_alias"], a["password_secret"], a["card_secret"], a["token"], card["number"],
                  vault.get(conn, a["password_secret"]).reveal()]
        leak = f"the page said: {a['email_alias']} card {card['number']}"   # a provider error that quotes them
        jobs.finish_step(conn, jobs.start_step(conn, job_id, "pay"), "error", leak, "/data/shot.png")
        conn.execute("UPDATE jobs SET last_error = ? WHERE id = ?", (leak, job_id))
    output = json.dumps([mcp_server.list_jobs(), mcp_server.get_job(job_id)])
    assert "the page said" in output and not [h for h in hidden if h in output] and "shot.png" not in output


def member_of(account_id: int) -> int:
    with db.open_db() as conn:
        return conn.execute("SELECT member_id FROM provider_accounts WHERE id = ?", (account_id,)).fetchone()[0]


def job_count() -> int:
    with db.open_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]


def test_request_activation_twice_is_one_job(account):
    first = mcp_server.request_activation(member_of(account), "streamly")
    second = mcp_server.request_activation(member_of(account), "streamly")
    assert first["result"] == "new" and second["result"] == "existing"
    assert first["job_id"] == second["job_id"] and job_count() == 1
    assert first["status"] == "pending_approval"
    assert first["approve_command"] == f"python -m act.cli approve {first['job_id']}"


@pytest.mark.parametrize("member, provider, message", [
    (None, "netflix", "Unknown provider"),          # not in PROVIDERS
    (999, "streamly", "No member with id 999"),     # member doesn't exist
    (None, "tunebox", "add-account"),               # member exists, no tunebox account yet
])
def test_request_activation_bad_input_creates_no_job(account, member, provider, message):
    with pytest.raises(ToolError, match=message):
        mcp_server.request_activation(member or member_of(account), provider)
    assert job_count() == 0


def test_requested_job_runs_only_after_approval(account, monkeypatch):
    job_id = mcp_server.request_activation(member_of(account), "streamly")["job_id"]
    assert claim() is None
    approve(monkeypatch, job_id)
    assert claim()["id"] == job_id
    again = mcp_server.request_activation(member_of(account), "streamly")   # now running: same job, nothing to approve
    assert again["result"] == "existing" and "approve_command" not in again


def test_no_secret_in_request_activation(account):
    with db.open_db() as conn:
        a = conn.execute("SELECT a.*, m.token FROM provider_accounts a JOIN members m ON m.id = a.member_id").fetchone()
        hidden = [a["email_alias"], a["password_secret"], a["card_secret"], a["token"],
                  vault.get(conn, a["password_secret"]).reveal(), json.loads(vault.get(conn, a["card_secret"]).reveal())["number"]]
    output = json.dumps(mcp_server.request_activation(a["member_id"], "streamly"))
    assert not [h for h in hidden if h in output]
