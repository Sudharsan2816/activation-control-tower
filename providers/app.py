"""create_app(config) builds one fake provider website.

Flows (the ones Bundled automates on real providers):
  signup -> verification code -> plan -> card -> active
  login  -> account -> cancel -> retention offer -> accept OR cancel
Admin switches put a CAPTCHA wall in front of signup and/or login.
"""
import hmac
import os
import secrets
from functools import partial
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from html import escape
from pydantic import BaseModel

from providers import captcha, mailer, pages, partner_api, store
from providers.config import ProviderConfig

DATA_DIR = Path(os.environ.get("ACT_DATA_DIR", "data"))


class Switches(BaseModel):
    captcha_signup: bool | None = None
    captcha_login: bool | None = None
    redesign: bool | None = None
    decline_cards: bool | None = None


SWITCHES = tuple(Switches.model_fields)


class FailPayment(BaseModel):
    email: str


def create_app(cfg: ProviderConfig, db_path: Path | None = None) -> FastAPI:
    db_path = db_path or DATA_DIR / f"{cfg.key}.sqlite3"
    store.init(db_path)
    app = FastAPI(title=cfg.display_name)
    page = partial(pages.layout, cfg)

    def html(title: str, body: str, status: int = 200) -> HTMLResponse:
        return HTMLResponse(page(title, body), status_code=status)

    def go(url: str) -> RedirectResponse:
        return RedirectResponse(url, status_code=303)  # 303 = after a POST, GET the next page

    # ---------- browser session: every visitor gets a 'sid' cookie ----------
    @app.middleware("http")
    async def ensure_session(request: Request, call_next):
        if request.url.path.startswith("/partner/"):
            return await call_next(request)  # the API has no browser session
        sid = request.cookies.get("sid")
        with store.open_db(db_path) as conn:
            known = sid and conn.execute("SELECT 1 FROM web_sessions WHERE sid = ?", (sid,)).fetchone()
            if not known:
                sid = secrets.token_urlsafe(24)
                conn.execute("INSERT INTO web_sessions (sid) VALUES (?)", (sid,))
        request.state.sid = sid
        response = await call_next(request)
        response.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=30 * 24 * 3600)
        return response

    def current_account(conn, request: Request):
        return conn.execute(
            "SELECT a.* FROM web_sessions s JOIN accounts a ON a.id = s.account_id WHERE s.sid = ?",
            (request.state.sid,),
        ).fetchone()

    def captcha_needed(conn, request: Request, switch: str) -> bool:
        if not store.get_setting(conn, switch):
            return False
        row = conn.execute("SELECT captcha_passed FROM web_sessions WHERE sid = ?",
                           (request.state.sid,)).fetchone()
        return row["captcha_passed"] == 0

    def show_wall(conn, request: Request, next_path: str, message: str | None = None,
                  status: int = 200) -> HTMLResponse:
        cid = secrets.token_urlsafe(12)
        conn.execute("INSERT INTO captchas (id, sid, answer) VALUES (?, ?, ?)",
                     (cid, request.state.sid, captcha.new_answer()))
        return html("Security check", pages.captcha_wall(cid, next_path, message), status)

    # ---------- pages ----------
    @app.get("/", response_class=HTMLResponse)
    def home():
        return html("Welcome", '<p><a href="/signup">Create account</a> | <a href="/login">Log in</a></p>')

    signup_fields = [("email", "Email", "email"), ("password", "Password", "password")]

    @app.get("/signup")
    def signup_form(request: Request):
        with store.open_db(db_path) as conn:
            if captcha_needed(conn, request, "captcha_signup"):
                return show_wall(conn, request, "/signup")
        return html("Create your account", pages.form("/signup", signup_fields, "Create account"))

    @app.post("/signup")
    def signup(request: Request, email: str = Form(...), password: str = Form(...)):
        email = email.strip().lower()
        with store.open_db(db_path) as conn:
            # Checked on POST too: hiding the form isn't protection, refusing the request is.
            if captcha_needed(conn, request, "captcha_signup"):
                return show_wall(conn, request, "/signup", status=403)
            if conn.execute("SELECT 1 FROM accounts WHERE email = ?", (email,)).fetchone():
                return html("Account already exists",
                            pages.error(f"An account with {email} already exists.")
                            + '<p><a href="/login">Log in</a></p>', 409)
            code = f"{secrets.randbelow(1_000_000):06d}"
            cur = conn.execute(
                "INSERT INTO accounts (email, password_hash, status, verify_code, created_via)"
                " VALUES (?, ?, 'pending_verification', ?, 'browser')",
                (email, store.hash_password(password), code),
            )
            # Log this browser in, and use up the CAPTCHA pass.
            conn.execute("UPDATE web_sessions SET account_id = ?, captcha_passed = 0 WHERE sid = ?",
                         (cur.lastrowid, request.state.sid))
            msg_id = mailer.queue_code(conn, email, code)
        mailer.deliver(db_path, cfg.key, msg_id)  # after commit: outbox pattern
        return go("/verify")

    verify_fields = [("code", "Verification code", "text")]

    @app.get("/verify", response_class=HTMLResponse)
    def verify_form():
        return html("Verify your email", "<p>We sent a 6-digit code to your email.</p>"
                    + pages.form("/verify", verify_fields, "Verify"))

    @app.post("/verify")
    def verify(request: Request, code: str = Form(...)):
        with store.open_db(db_path) as conn:
            acct = current_account(conn, request)
            if acct is None or acct["status"] != "pending_verification":
                return go("/account")
            if not hmac.compare_digest(code.strip(), acct["verify_code"]):
                return html("Verify your email", pages.error("That code is not correct.")
                            + pages.form("/verify", verify_fields, "Verify"), 400)
            conn.execute("UPDATE accounts SET status = 'needs_plan', verify_code = NULL WHERE id = ?",
                         (acct["id"],))
        return go("/plan")

    @app.get("/plan", response_class=HTMLResponse)
    def plan_form():
        radios = "".join(
            f'<label><input type="radio" name="plan" value="{k}" required> {escape(v)}</label>'
            for k, v in cfg.plans.items()
        )
        return html("Choose your plan",
                    f'<form method="post" action="/plan">{radios}<button type="submit">Continue</button></form>')

    @app.post("/plan")
    def choose_plan(request: Request, plan: str = Form(...)):
        if plan not in cfg.plans:
            return html("Choose your plan", pages.error("Unknown plan."), 400)
        with store.open_db(db_path) as conn:
            acct = current_account(conn, request)
            if acct is None or acct["status"] != "needs_plan":
                return go("/account")
            conn.execute("UPDATE accounts SET status = 'needs_payment', plan = ? WHERE id = ?",
                         (plan, acct["id"]))
        return go("/payment")

    card_fields = [("card_number", "Card number", "text"), ("expiry", "Expiry (MM/YY)", "text"),
                   ("cvc", "CVC", "password"), ("name_on_card", "Name on card", "text")]

    def payment_page(acct, problem: str | None = None) -> HTMLResponse:
        # The same form starts a subscription and replaces a card that stopped working.
        update = acct is not None and acct["status"] == "payment_failed"
        return html("Update payment method" if update else "Payment details",
                    (pages.error(problem) if problem else "")
                    + pages.form("/payment", card_fields, "Save new card" if update else "Start subscription"),
                    400 if problem else 200)

    @app.get("/payment", response_class=HTMLResponse)
    def payment_form(request: Request):
        with store.open_db(db_path) as conn:
            acct = current_account(conn, request)
        return payment_page(acct)

    @app.post("/payment")
    def payment(request: Request, card_number: str = Form(...), expiry: str = Form(...),
                cvc: str = Form(...), name_on_card: str = Form(...)):
        digits = card_number.replace(" ", "")
        with store.open_db(db_path) as conn:
            acct = current_account(conn, request)
            if acct is None or acct["status"] not in ("needs_payment", "payment_failed"):
                return go("/account")
            if not (digits.isdigit() and len(digits) == 16):
                return payment_page(acct, "Card number must be 16 digits.")
            if store.get_setting(conn, "decline_cards"):
                return payment_page(acct, "Your card was declined.")
            conn.execute("UPDATE accounts SET status = 'active', card_last4 = ? WHERE id = ?",
                         (digits[-4:], acct["id"]))  # last 4 only
        return go("/account")

    login_fields = [("email", "Email", "email"), ("password", "Password", "password")]

    @app.get("/login")
    def login_form(request: Request):
        with store.open_db(db_path) as conn:
            if captcha_needed(conn, request, "captcha_login"):
                return show_wall(conn, request, "/login")
        return html("Log in", pages.form("/login", login_fields, "Log in"))

    @app.post("/login")
    def login(request: Request, email: str = Form(...), password: str = Form(...)):
        with store.open_db(db_path) as conn:
            if captcha_needed(conn, request, "captcha_login"):
                return show_wall(conn, request, "/login", status=403)
            acct = conn.execute("SELECT * FROM accounts WHERE email = ?",
                                (email.strip().lower(),)).fetchone()
            if acct is None or not store.check_password(password, acct["password_hash"]):
                return html("Log in", pages.error("Email or password is incorrect.")
                            + pages.form("/login", login_fields, "Log in"), 401)
            conn.execute("UPDATE web_sessions SET account_id = ?, captcha_passed = 0 WHERE sid = ?",
                         (acct["id"], request.state.sid))
        return go("/account")

    @app.post("/logout")
    def logout(request: Request):
        with store.open_db(db_path) as conn:
            conn.execute("UPDATE web_sessions SET account_id = NULL WHERE sid = ?", (request.state.sid,))
        return go("/login")

    @app.get("/account")
    def account(request: Request):
        with store.open_db(db_path) as conn:
            acct = current_account(conn, request)
        if acct is None:
            return go("/login")
        card = f"**** {acct['card_last4']}" if acct["card_last4"] else "-"
        body = (
            "<dl>"
            f'<dt>Email</dt><dd id="email">{escape(acct["email"])}</dd>'
            f'<dt>Status</dt><dd id="status">{acct["status"]}</dd>'
            f'<dt>Plan</dt><dd id="plan">{escape(acct["plan"] or "-")}</dd>'
            f"<dt>Card</dt><dd>{card}</dd>"
            f'<dt>Offer</dt><dd id="discount">{escape(acct["discount"] or "-")}</dd>'
            "</dl>"
        )
        if acct["status"] == "payment_failed":
            body += ('<p class="error">We could not charge your card. Your service is paused.</p>'
                     '<p><a class="button" href="/payment">Update payment method</a></p>')
        if acct["status"] in ("active", "payment_failed"):
            body += '<form method="post" action="/cancel"><button type="submit">Cancel subscription</button></form>'
        body += '<form method="post" action="/logout"><button type="submit">Log out</button></form>'
        return html("Your account", body)

    @app.post("/cancel")
    def cancel_start(request: Request):
        with store.open_db(db_path) as conn:
            acct = current_account(conn, request)
            redesigned = store.get_setting(conn, "redesign")
        if acct is None or acct["status"] not in ("active", "payment_failed"):
            return go("/account")
        # 'redesign' = the provider shipped new wording overnight and told nobody.
        accept, leave = (("Keep my plan at 50% off", "Continue to cancel") if redesigned
                         else ("Accept offer", "No thanks, cancel my subscription"))
        return html("Before you go", (
            '<p id="retention-offer">Stay with us and get <b>50% off for the next 3 months</b>.</p>'
            '<form method="post" action="/cancel/confirm">'
            '<button type="submit" name="choice" value="accept_offer">' + accept + '</button>'
            '<button type="submit" name="choice" value="cancel">' + leave + '</button>'
            "</form>"))

    @app.post("/cancel/confirm")
    def cancel_confirm(request: Request, choice: str = Form(...)):
        with store.open_db(db_path) as conn:
            acct = current_account(conn, request)
            if acct is None or acct["status"] not in ("active", "payment_failed"):
                return go("/account")
            if choice == "accept_offer":
                conn.execute("UPDATE accounts SET discount = '50% off for 3 months' WHERE id = ?", (acct["id"],))
            elif choice == "cancel":
                conn.execute("UPDATE accounts SET status = 'cancelled' WHERE id = ?", (acct["id"],))
            else:
                return html("Before you go", pages.error("Unknown choice."), 400)
        return go("/account")

    # ---------- CAPTCHA ----------
    @app.get("/captcha/{cid}.png")
    def captcha_image(cid: str, request: Request):
        with store.open_db(db_path) as conn:
            row = conn.execute("SELECT answer FROM captchas WHERE id = ? AND sid = ?",
                               (cid, request.state.sid)).fetchone()
        if row is None:
            return Response(status_code=404)
        return Response(captcha.render_png(row["answer"]), media_type="image/png",
                        headers={"Cache-Control": "no-store"})

    @app.post("/captcha")
    def captcha_solve(request: Request, captcha_id: str = Form(...), answer: str = Form(...),
                      next: str = Form("/")):
        if not next.startswith("/") or next.startswith("//"):
            next = "/"  # only redirect inside this site (no open redirect)
        with store.open_db(db_path) as conn:
            row = conn.execute("SELECT * FROM captchas WHERE id = ? AND sid = ? AND used = 0",
                               (captcha_id, request.state.sid)).fetchone()
            if row is not None:
                conn.execute("UPDATE captchas SET used = 1 WHERE id = ?", (captcha_id,))
            if row is not None and hmac.compare_digest(answer.strip().upper(), row["answer"]):
                conn.execute("UPDATE web_sessions SET captcha_passed = 1 WHERE sid = ?", (request.state.sid,))
                return go(next)
            return show_wall(conn, request, next, "That didn't match. Try this new one.", 400)

    # ---------- admin (local demo only; a real admin page would need auth) ----------
    @app.get("/admin", response_class=HTMLResponse)
    def admin():
        with store.open_db(db_path) as conn:
            sign = store.get_setting(conn, "captcha_signup")
            log = store.get_setting(conn, "captcha_login")
            accounts = conn.execute("SELECT * FROM accounts ORDER BY id DESC LIMIT 20").fetchall()
            outbox = conn.execute("SELECT * FROM outbox ORDER BY created_at DESC LIMIT 20").fetchall()
        checked = lambda on: "checked" if on else ""
        body = (
            '<form method="post" action="/admin/settings">'
            f'<label><input type="checkbox" name="captcha_signup" value="1" {checked(sign)}> CAPTCHA at signup</label>'
            f'<label><input type="checkbox" name="captcha_login" value="1" {checked(log)}> CAPTCHA at login</label>'
            '<button type="submit">Save</button></form><h3>Accounts</h3><table>'
            "<tr><th>id</th><th>email</th><th>status</th><th>plan</th><th>via</th><th>offer</th></tr>"
            + "".join(f"<tr><td>{a['id']}</td><td>{escape(a['email'])}</td><td>{a['status']}</td>"
                      f"<td>{a['plan'] or ''}</td><td>{a['created_via']}</td><td>{a['discount'] or ''}</td></tr>"
                      for a in accounts)
            + "</table><h3>Outbox (verification emails)</h3><table>"
            "<tr><th>to</th><th>code</th><th>delivered</th><th>attempts</th><th>last error</th></tr>"
            + "".join(f"<tr><td>{escape(m['to_email'])}</td><td>{m['code']}</td><td>{m['delivered']}</td>"
                      f"<td>{m['attempts']}</td><td>{escape(m['last_error'] or '')}</td></tr>" for m in outbox)
            + '</table><form method="post" action="/admin/outbox/redeliver">'
              '<button type="submit">Re-send undelivered</button></form>'
        )
        return html(f"{cfg.display_name} admin", body)

    @app.post("/admin/settings")
    def admin_settings(captcha_signup: str | None = Form(None), captcha_login: str | None = Form(None)):
        # An unticked checkbox is simply missing from the form, so None means "off".
        with store.open_db(db_path) as conn:
            store.set_setting(conn, "captcha_signup", captcha_signup is not None)
            store.set_setting(conn, "captcha_login", captcha_login is not None)
        return go("/admin")

    @app.post("/admin/api/settings")
    def admin_api_settings(body: Switches):
        """JSON version, so the demo script can flip switches."""
        with store.open_db(db_path) as conn:
            for key, value in body.model_dump(exclude_none=True).items():
                store.set_setting(conn, key, value)
            return {k: store.get_setting(conn, k) for k in SWITCHES}

    @app.post("/admin/api/fail-payment")
    def admin_fail_payment(body: FailPayment):
        """The provider's monthly charge did not go through, so it pauses the service."""
        with store.open_db(db_path) as conn:
            cur = conn.execute("UPDATE accounts SET status = 'payment_failed' WHERE email = ? AND status = 'active'",
                               (body.email.lower(),))
        return {"changed": cur.rowcount}

    @app.post("/admin/outbox/redeliver")
    def admin_redeliver():
        with store.open_db(db_path) as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM outbox WHERE delivered = 0")]
        for msg_id in ids:
            mailer.deliver(db_path, cfg.key, msg_id)
        return go("/admin")

    if cfg.partner_api:
        app.include_router(partner_api.make_router(cfg, db_path))

    return app
