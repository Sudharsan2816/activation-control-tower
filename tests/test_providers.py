"""Stage 1 checks for the fake providers. Run: pytest -q"""
import re
import sqlite3

from fastapi.testclient import TestClient

from providers.app import create_app
from providers.config import ProviderConfig

CFG = ProviderConfig(key="testflix", display_name="Testflix", color="#333",
                     plans={"basic": "Basic"}, partner_api=True)


def client(tmp_path) -> TestClient:
    return TestClient(create_app(CFG, db_path=tmp_path / "p.sqlite3"))  # follows redirects, keeps cookies


def query(tmp_path, sql, *args):
    conn = sqlite3.connect(tmp_path / "p.sqlite3")
    try:
        return conn.execute(sql, args).fetchone()
    finally:
        conn.close()


def test_signup_to_active(tmp_path):
    c = client(tmp_path)
    r = c.post("/signup", data={"email": "m1@alias.test", "password": "pw-123456"})
    assert r.url.path == "/verify"
    (code,) = query(tmp_path, "SELECT code FROM outbox WHERE to_email = ?", "m1@alias.test")
    assert c.post("/verify", data={"code": "000000" if code != "000000" else "111111"}).status_code == 400
    assert c.post("/verify", data={"code": code}).url.path == "/plan"
    assert c.post("/plan", data={"plan": "basic"}).url.path == "/payment"
    r = c.post("/payment", data={"card_number": "4242 4242 4242 4242", "expiry": "12/30",
                                 "cvc": "123", "name_on_card": "M One"})
    assert r.url.path == "/account" and 'id="status">active' in r.text
    # second signup with the same email is refused
    assert c.post("/signup", data={"email": "m1@alias.test", "password": "x" * 8}).status_code == 409


def test_captcha_wall_blocks_signup_until_a_person_solves_it(tmp_path):
    c = client(tmp_path)
    c.post("/admin/api/settings", json={"captcha_signup": True})
    r = c.post("/signup", data={"email": "m2@alias.test", "password": "pw-123456"})
    assert r.status_code == 403 and 'id="captcha-wall"' in r.text
    cid = re.search(r'name="captcha_id" value="([^"]+)"', r.text).group(1)
    assert c.get(f"/captcha/{cid}.png").headers["content-type"] == "image/png"
    # The test plays the human: it reads the answer from the provider's DB, not the image.
    (answer,) = query(tmp_path, "SELECT answer FROM captchas WHERE id = ?", cid)
    r = c.post("/captcha", data={"captcha_id": cid, "answer": answer.lower(), "next": "/signup"})
    assert r.url.path == "/signup" and 'id="captcha-wall"' not in r.text
    assert c.post("/signup", data={"email": "m2@alias.test", "password": "pw-123456"}).url.path == "/verify"


def test_reused_session_skips_login_captcha(tmp_path):
    c = client(tmp_path)
    c.post("/signup", data={"email": "m3@alias.test", "password": "pw-123456"})
    c.post("/admin/api/settings", json={"captcha_login": True})
    # Same cookie jar = reused session: /account works with no login page at all.
    assert c.get("/account").url.path == "/account"
    # A fresh browser has no session and hits the wall.
    fresh = TestClient(c.app)
    assert 'id="captcha-wall"' in fresh.get("/login").text


def test_partner_api_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_API_KEY_TESTFLIX", "k")
    c = client(tmp_path)
    headers = {"Authorization": "Bearer k", "Idempotency-Key": "job-1"}
    body = {"email": "m4@alias.test", "password": "pw-123456", "plan": "basic", "payment_token": "tok_abc"}
    r1 = c.post("/partner/v1/accounts", json=body, headers=headers)
    r2 = c.post("/partner/v1/accounts", json=body, headers=headers)  # a retry
    assert r1.status_code == r2.status_code == 201
    assert r1.json() == r2.json() and r2.headers["Idempotent-Replayed"] == "true"
    bad = c.post("/partner/v1/accounts", json={**body, "email": "other@alias.test"}, headers=headers)
    assert bad.status_code == 422  # same key, different request
    assert query(tmp_path, "SELECT COUNT(*) FROM accounts")[0] == 1
    assert c.post("/partner/v1/accounts", json=body,
                  headers={"Authorization": "Bearer wrong", "Idempotency-Key": "x"}).status_code == 401
