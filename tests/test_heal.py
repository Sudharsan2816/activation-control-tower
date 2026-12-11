"""Page repair: what may be proposed, who decides, what is remembered. Run: pytest -q"""
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from act import accounts, db, heal, jobs, llm, server

OLD, NEW, TRAP = "No thanks, cancel my subscription", "Continue to cancel", "Keep my plan at 50% off"


def need(buttons=(TRAP, NEW)):
    return heal.NeedsRepair("streamly", OLD, "END the subscription", "Before you go", list(buttons))


def proposal(button=NEW, confidence="high"):
    return heal.Proposal(button=button, confidence=confidence, reason="r")


@pytest.fixture
def handoff_id(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "ct.sqlite3")
    monkeypatch.setenv("VAULT_KEY", Fernet.generate_key().decode())
    db.init()
    with db.open_db() as conn:
        acct = accounts.create_provider_account(conn, accounts.create_member(conn, "P"), "streamly")
        job, _ = jobs.create_job(conn, acct, "cancel")
        hid = conn.execute("INSERT INTO handoffs (job_id, kind, step) VALUES (?, 'repair', ?)",
                           (job["id"], OLD)).lastrowid
        heal.save_proposal(conn, hid, need(), proposal(), "test")
    return hid


def test_code_rejects_bad_proposals():
    assert heal.validate(need(), proposal()) is None
    assert heal.validate(need(), proposal(button="Delete everything"))   # not on the page
    assert heal.validate(need(), proposal(button=None))
    assert heal.validate(need(), proposal(confidence="low"))
    assert heal.validate(need([NEW, NEW]), proposal())                   # two buttons, same name


def test_offline_matcher_picks_cancel_and_refuses_to_guess():
    assert heal.match_offline(need()).button == NEW
    assert heal.match_offline(need(["Yes", "Maybe"])).button is None


def test_model_failure_falls_back_and_says_so(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(heal, "ask_model", lambda n: (proposal(), heal.MODEL))
    assert heal.propose(need())[1] == heal.MODEL

    def down(n):
        raise llm.LLMError("APIConnectionError")
    monkeypatch.setattr(heal, "ask_model", down)
    p, source = heal.propose(need())
    assert p.button == NEW and source == heal.OFFLINE


def test_model_sees_only_goal_heading_and_buttons(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    sent = {}
    def parse(**kw):
        sent.update(kw)
        return SimpleNamespace(parsed_output=proposal())
    monkeypatch.setattr(llm.anthropic, "Anthropic",
                        lambda **kw: SimpleNamespace(messages=SimpleNamespace(parse=parse)))
    assert heal.ask_model(need())[0].button == NEW
    text = sent["messages"][0]["content"]
    assert NEW in text and TRAP in text and "@" not in text
    assert sent["output_format"] is heal.Proposal


def groq_answer(monkeypatch, status=200, content=None):
    """Fake Groq: records the request, returns one canned reply. No network in tests."""
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    sent = {}
    def post(url, json, headers, timeout):
        sent.update(url=url, body=json, headers=headers)
        return httpx.Response(status, json={"choices": [{"message": {"content": content}}]},
                              request=httpx.Request("POST", url))
    monkeypatch.setattr(llm.httpx, "post", post)
    return sent


def test_groq_gets_a_strict_schema_and_its_answer_is_used(monkeypatch):
    sent = groq_answer(monkeypatch, content=proposal().model_dump_json())
    p, source = heal.propose(need())
    assert p.button == NEW and source == llm.GROQ_MODEL
    fmt = sent["body"]["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    assert fmt["json_schema"]["schema"]["additionalProperties"] is False      # from extra="forbid"
    assert TRAP in sent["body"]["messages"][1]["content"] and "@" not in str(sent["body"])


@pytest.mark.parametrize("status, content", [
    (429, None),                                        # rate limited
    (200, '{"button": "Continue to cancel"}'),          # missing fields: fails our own validation
    (200, "not json"),
])
def test_groq_problems_fall_back_to_offline(monkeypatch, status, content):
    groq_answer(monkeypatch, status, content)
    p, source = heal.propose(need())
    assert source == heal.OFFLINE and p.button == NEW


def test_claude_key_wins_over_groq_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    assert llm.provider() == "claude"


def test_only_an_approved_name_is_remembered(handoff_id):
    with db.open_db() as conn:
        assert heal.approved_name(conn, "streamly", OLD) is None      # proposed is not approved
        assert heal.decide(conn, handoff_id, approve=True)
        assert not heal.decide(conn, handoff_id, approve=False)       # the first answer counts
        assert heal.approved_name(conn, "streamly", OLD) == NEW
        assert heal.approved_name(conn, "tunebox", OLD) is None       # per provider


def test_reject_over_http_is_not_remembered(handoff_id):
    c = TestClient(server.app)
    assert NEW in c.get(f"/handoffs/{handoff_id}").text
    assert c.post(f"/handoffs/{handoff_id}/events", json={"kind": "click", "x": 1, "y": 1}).status_code == 409
    assert c.post(f"/handoffs/{handoff_id}/decision", data={"answer": "reject"}).status_code == 200
    assert c.post(f"/handoffs/{handoff_id}/decision", data={"answer": "approve"}).status_code == 409
    with db.open_db() as conn:
        assert heal.approved_name(conn, "streamly", OLD) is None
