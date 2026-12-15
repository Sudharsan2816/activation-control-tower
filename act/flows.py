"""Browser flows: what the robot does on a provider's website.

Two ideas:
1. PER-PROVIDER CONFIG. The steps are generic; each provider is a dict of URLs and
   labels. A new provider with the same kind of pages = a new config entry.
2. STATE-DRIVEN, NOT STEP-POINTER-DRIVEN. Each attempt first asks the provider
   "where does this account stand?" and then does only the missing steps. So a
   retry after a crash never creates a second account and never pays twice.
"""
import json
import os
from contextlib import contextmanager
from urllib.parse import urlparse

from playwright.sync_api import Page

from act import accounts, db, heal, inbox, jobs, vault
from act.config import PROVIDERS, SCREENSHOT_DIR

MAX_STATE_STEPS = 5  # never loop forever on an account state we don't understand
# Demo pace: type each field one key at a time, this many ms per key, so an audience can follow it. 0 = fill at once.
TYPE_DELAY_MS = int(os.environ.get("ACT_TYPE_DELAY_MS", "0"))


class TransientError(Exception):
    """Might work if we try again later (timeout, page slow, code not arrived yet)."""


class PermanentError(Exception):
    """Retrying won't help (wrong password, unknown page state). A person must look."""


class NeedsHuman(Exception):
    """A CAPTCHA wall. Only a person may solve it."""

    def __init__(self, where: str):
        super().__init__(f"CAPTCHA wall at {where}")
        self.where = where  # 'signup' | 'login'


def secret_fields(page: Page) -> list:
    """Inputs that must be blacked out in every screenshot and live-view frame."""
    return [page.locator("input[type=password]"), page.locator("#card_number"), page.locator("#cvc")]


class Run:
    """Everything one job attempt needs: the page, the job, the account, the config."""

    def __init__(self, job, account, page: Page, session_kind: str = "new"):
        self.job, self.account, self.page = job, account, page
        self.cfg = PROVIDERS[account["provider"]]
        self.options = json.loads(job["options"] or "{}")  # e.g. {"retention": "accept_offer"}
        self.session_kind = session_kind  # 'new' = fresh browser, 'reused' = saved login loaded
        self.captcha_walls = 0
        # A routine scheduled check runs in the background at full speed; everything else at the demo pace.
        self.type_delay_ms = 0 if self.options.get("auto") else TYPE_DELAY_MS
        self.shots = 0

    def url(self, path: str) -> str:
        return self.cfg["base_url"] + path

    def path(self) -> str:
        return urlparse(self.page.url).path

    def secret(self, name: str) -> vault.Secret:
        with db.open_db() as conn:
            return vault.get(conn, name)

    def screenshot(self, label: str) -> str:
        """Screenshot with password and card fields blacked out (mask)."""
        self.shots += 1
        path = SCREENSHOT_DIR / self.job["id"] / f"{self.job['attempts']}{self.shots:02d}-{label}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(path), full_page=True, mask=secret_fields(self.page))
        return str(path)

    @contextmanager
    def step(self, name: str):
        """Records the step in job_steps: ok / error / waiting_human, with a screenshot."""
        with db.open_db() as conn:
            step_id = jobs.start_step(conn, self.job["id"], name)
        try:
            yield
        except (NeedsHuman, heal.NeedsRepair) as exc:
            self._finish(step_id, "waiting_human", str(exc), name)
            raise
        except Exception as exc:
            self._finish(step_id, "error", f"{type(exc).__name__}: {exc}"[:500], name)
            raise
        else:
            self._finish(step_id, "ok", None, name)

    def _finish(self, step_id: int, status: str, detail: str | None, name: str) -> None:
        try:
            shot = self.screenshot(name)
        except Exception:
            shot = None  # a failed screenshot must never hide the real error
        with db.open_db() as conn:
            jobs.finish_step(conn, step_id, status, detail, shot)


# ---------- small helpers ----------

def type_into(run: Run, field, text: str) -> None:
    """Fill a field. At demo pace, type it key by key so people can watch it being filled in."""
    delay = run.type_delay_ms
    if delay <= 0:
        return field.fill(text)
    field.fill("")
    # The whole field may take longer than the usual 10 s wait, so give it its own limit.
    field.press_sequentially(text, delay=delay, timeout=len(text) * delay + 10_000)


def wall_visible(page: Page) -> bool:
    """Is a CAPTCHA wall on screen? We look for it; we never try to read or solve it."""
    wall = page.locator("#captcha-wall").or_(page.get_by_role("heading", name="Security check"))
    return wall.count() > 0


def check_captcha(run: Run, where: str) -> None:
    if wall_visible(run.page):
        raise NeedsHuman(where)


def find_button(run: Run, name: str, goal: str):
    """The scripted button; else the name a person approved earlier; else ask for a repair."""
    # exact: a partial match would let "Start subscription" click "Start subscription with annual plan".
    scripted = run.page.get_by_role("button", name=name, exact=True)
    if scripted.count():
        return scripted
    with db.open_db() as conn:
        renamed = heal.approved_name(conn, run.account["provider"], name)
    if renamed:
        button = run.page.get_by_role("button", name=renamed, exact=True)
        if button.count() == 1:
            return button
    heading = run.page.locator("h1")
    raise heal.NeedsRepair(run.account["provider"], name, goal,
                           heading.first.inner_text() if heading.count() else "",
                           [b.inner_text().strip() for b in run.page.get_by_role("button").all()])


def submit(run: Run, button: str, goal: str | None = None) -> None:
    """Click a submit button and wait for the next page to load.
    goal = what the click must achieve, in words; used only if the button was renamed."""
    target = find_button(run, button, goal or f"do what the button '{button}' did")
    with run.page.expect_navigation():
        target.click()


def error_text(run: Run) -> str:
    err = run.page.locator("#error")
    return err.inner_text() if err.count() else ""


def read_status(run: Run) -> str:
    with run.step("read_status"):
        run.page.goto(run.url("/account"))
        if run.path() != "/account":
            raise TransientError("not logged in when reading account status")
        return run.page.locator("#status").inner_text().strip()


# ---------- the steps ----------

def signup_or_login(run: Run) -> str:
    page, alias = run.page, run.account["email_alias"]
    password = run.secret(run.account["password_secret"])
    with run.step("open_signup"):
        page.goto(run.url("/signup"))
        check_captcha(run, "signup")
    with run.step("submit_signup"):
        type_into(run, page.get_by_label("Email"), alias)
        type_into(run, page.get_by_label("Password"), password.reveal())
        submit(run, "Create account")
        check_captcha(run, "signup")  # the wall can also come back on submit
        if run.path() == "/verify":
            return "pending_verification"
        if "already exists" not in error_text(run):
            raise TransientError(f"signup did not reach /verify (at {run.path()}): {error_text(run)}")
    # "already exists": an earlier attempt of THIS job created it. Log in and continue.
    login(run, alias, password)
    return read_status(run)


def login(run: Run, alias: str, password: vault.Secret) -> None:
    page = run.page
    with run.step("open_login"):
        page.goto(run.url("/login"))
        check_captcha(run, "login")
    with run.step("submit_login"):
        type_into(run, page.get_by_label("Email"), alias)
        type_into(run, page.get_by_label("Password"), password.reveal())
        submit(run, "Log in")
        check_captcha(run, "login")
        if run.path() != "/account":
            if "incorrect" in error_text(run):
                raise PermanentError("login rejected: stored credentials are wrong")
            raise TransientError(f"login did not reach /account: {error_text(run)}")


def enter_code(run: Run) -> None:
    with run.step("enter_code"):
        with db.open_db() as conn:
            code = inbox.code_for_job(conn, run.job["id"])  # reuse if this job already claimed one
        if code is None:
            code = inbox.wait_for_code(run.job["id"], run.account["email_alias"],
                                       not_before=run.job["created_at"], timeout_s=60)
        if code is None:
            raise TransientError("no verification code arrived within 60 s")
        run.page.goto(run.url("/verify"))
        type_into(run, run.page.get_by_label("Verification code"), code)
        submit(run, "Verify")
        if run.path() != "/plan":
            raise TransientError(f"code was not accepted: {error_text(run)}")


def choose_plan(run: Run) -> None:
    with run.step("choose_plan"):
        run.page.goto(run.url("/plan"))
        run.page.get_by_label(run.cfg["plan_label"]).check()
        submit(run, "Continue")
        if run.path() != "/payment":
            raise TransientError(f"plan not accepted: {error_text(run)}")


def enter_card(run: Run, card: dict, button: str) -> None:
    page = run.page
    page.goto(run.url("/payment"))
    type_into(run, page.get_by_label("Card number"), card["number"])
    type_into(run, page.get_by_label("Expiry (MM/YY)"), card["expiry"])
    type_into(run, page.get_by_label("CVC"), card["cvc"])
    type_into(run, page.get_by_label("Name on card"), card["name"])
    run.screenshot("payment_filled_masked")  # proof the mask works: card fields are black boxes
    submit(run, button)
    if "declined" in error_text(run):
        raise PermanentError("the provider declined the card")  # trying again gets the card blocked
    if run.path() != "/account":
        raise TransientError(f"payment not accepted: {error_text(run)}")


def pay(run: Run) -> None:
    with run.step("pay"):
        enter_card(run, json.loads(run.secret(run.account["card_secret"]).reveal()), "Start subscription")


NEXT_STEP = {"pending_verification": enter_code, "needs_plan": choose_plan, "needs_payment": pay}


def activate(run: Run) -> str:
    status = signup_or_login(run)
    for _ in range(MAX_STATE_STEPS):
        if status == "active":
            return status
        step = NEXT_STEP.get(status)
        if step is None:
            raise PermanentError(f"unexpected account status '{status}'")
        step(run)
        status = read_status(run)
    raise PermanentError(f"account not active after {MAX_STATE_STEPS} steps (status '{status}')")


def open_account(run: Run) -> str:
    """Go to the account page. With a saved session this needs NO login (so no login CAPTCHA)."""
    with run.step("open_account"):
        run.page.goto(run.url("/account"))
        if run.path() == "/account":
            return run.page.locator("#status").inner_text().strip()
    # The saved session is missing or expired: log in (this is where a login CAPTCHA can appear).
    login(run, run.account["email_alias"], run.secret(run.account["password_secret"]))
    return read_status(run)


def cancel(run: Run) -> str:
    """Cancel, applying the member's policy to the retention offer.
    options.retention: 'cancel' (default) or 'accept_offer'."""
    policy = run.options.get("retention", "cancel")
    status = open_account(run)
    if status == "cancelled":
        return status  # already done (e.g. by an earlier attempt): nothing to do
    if status not in ("active", "payment_failed"):
        raise PermanentError(f"cannot cancel an account in status '{status}'")
    if policy == "accept_offer" and run.page.locator("#discount").inner_text().strip() != "-":
        return status  # offer already accepted by an earlier attempt
    with run.step("start_cancel"):
        submit(run, "Cancel subscription")
        if run.page.locator("#retention-offer").count() == 0:
            raise TransientError("retention offer page did not appear")
    with run.step(f"retention_{policy}"):
        if policy == "accept_offer":
            submit(run, "Accept offer", "accept the discount and KEEP the subscription")
        else:
            submit(run, "No thanks, cancel my subscription",
                   "refuse the discount and END the subscription, so the member is not billed again")
    status = read_status(run)
    expected = "active" if policy == "accept_offer" else "cancelled"
    if status != expected:
        raise TransientError(f"after '{policy}' the status is '{status}', expected '{expected}'")
    return status


def check(run: Run) -> str:
    """Read the provider's own status. Changes nothing."""
    return open_account(run)


def fix_payment(run: Run) -> str:
    """The provider refused the card: save a new one. State-driven like the rest, so safe to retry."""
    status = open_account(run)
    if status == "active":
        return status  # an earlier attempt already fixed it
    if status != "payment_failed":
        raise PermanentError(f"cannot repair the payment of an account in status '{status}'")
    with run.step("replace_card"):
        with db.open_db() as conn:
            card = json.loads(accounts.replace_card(conn, run.account, run.job["id"]))
        enter_card(run, card, "Save new card")
    status = read_status(run)
    if status != "active":
        raise TransientError(f"card saved but the status is '{status}'")
    return status


ACTIONS = {"activate": activate, "cancel": cancel, "check": check, "fix_payment": fix_payment}
