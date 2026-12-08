"""Stage 5 checks: the partner-API adapter against the real fake provider app. Run: pytest -q"""
import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from act import accounts, db, jobs, partner
from act.flows import PermanentError
from providers.app import create_app
from providers.config import ProviderConfig


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "ct.sqlite3")
    monkeypatch.setenv("VAULT_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("PARTNER_API_KEY_TUNEBOX", "pk")
    provider = create_app(ProviderConfig(key="tunebox", display_name="Tunebox", color="#000",
                                         plans={"individual": "Individual"}, partner_api=True),
                          db_path=tmp_path / "tb.sqlite3")
    tc = TestClient(provider)
    # Route the adapter's httpx calls into the in-process provider app.
    def forward(req: httpx.Request) -> httpx.Response:
        r = tc.request(req.method, req.url.path, content=req.content, headers=dict(req.headers))
        return httpx.Response(r.status_code, content=r.content, headers={"content-type": "application/json"})

    monkeypatch.setattr(partner, "_client", lambda p: httpx.Client(
        transport=httpx.MockTransport(forward), base_url="http://testserver/partner/v1",
        headers={"Authorization": "Bearer pk"}))
    db.init()
    with db.open_db() as conn:
        acct_id = accounts.create_provider_account(conn, accounts.create_member(conn, "P"), "tunebox")
        job, _ = jobs.create_job(conn, acct_id, "activate")
        acct = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (acct_id,)).fetchone()
    return job, acct, tmp_path


def test_activate_twice_makes_one_account(setup):
    job, acct, tmp_path = setup
    assert partner.activate(job, acct) == "active"
    assert partner.activate(job, acct) == "active"   # a retry of the SAME job: replayed, not re-created
    import sqlite3
    assert sqlite3.connect(tmp_path / "tb.sqlite3").execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1


def test_cancel_and_no_silent_offer(setup):
    job, acct, _ = setup
    partner.activate(job, acct)
    with db.open_db() as conn:
        acct = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (acct["id"],)).fetchone()
        cancel_job, _ = jobs.create_job(conn, acct["id"], "cancel")
        offer_job, _ = jobs.create_job(conn, acct["id"], "cancel", "2", {"retention": "accept_offer"})
    with pytest.raises(PermanentError):
        partner.cancel(offer_job, acct)                # the API has no offers: say so, don't cancel
    assert partner.cancel(cancel_job, acct) == "cancelled"


def test_card_number_never_sent():
    card = '{"number": "4000123412341234", "cvc": "123"}'
    token = partner.payment_token(card)
    assert token.startswith("tok_") and "4000123412341234" not in token
