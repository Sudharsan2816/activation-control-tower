"""Browser flows: what the robot does on a provider's website.

Two ideas:
1. PER-PROVIDER CONFIG. The steps are generic; each provider is a dict of URLs and
   labels. A new provider with the same kind of pages = a new config entry.
2. STATE-DRIVEN, NOT STEP-POINTER-DRIVEN. Each attempt first asks the provider
   "where does this account stand?" and then does only the missing steps. So a
   retry after a crash never creates a second account and never pays twice.
"""
import json
from contextlib import contextmanager
from urllib.parse import urlparse

from playwright.sync_api import Page

from act import db, inbox, jobs, vault
from act.config import PROVIDERS, SCREENSHOT_DIR

MAX_STATE_STEPS = 5  # never loop forever on an account state we don't understand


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
        path = SCREENSHOT_DIR / self.job["id"] / f"{self.shots:02d}-{label}.png"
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
        except NeedsHuman as exc:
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

def wall_visible(page: Page) -> bool:
    """Is a CAPTCHA wall on screen? We look for it; we never try to read or solve it."""
    wall = page.locator("#captcha-wall").or_(page.get_by_role("heading", name="Security check"))
    return wall.count() > 0


def check_captcha(run: Run, where: str) -> None:
    if wall_visible(run.page):
        raise NeedsHuman(where)


def submit(run: Run, button: str) -> None:
    """Click a submit button and wait for the next page to load."""
    with run.page.expect_navigation():
        run.page.get_by_role("button", name=button).click()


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
        page.get_by_label("Email").fill(alias)
        page.get_by_label("Password").fill(password.reveal())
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
        page.get_by_label("Email").fill(alias)
        page.get_by_label("Password").fill(password.reveal())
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
        run.page.get_by_label("Verification code").fill(code)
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


def pay(run: Run) -> None:
    with run.step("pay"):
        card = json.loads(run.secret(run.account["card_secret"]).reveal())
        page = run.page
        page.goto(run.url("/payment"))
        page.get_by_label("Card number").fill(card["number"])
        page.get_by_label("Expiry (MM/YY)").fill(card["expiry"])
        page.get_by_label("CVC").fill(card["cvc"])
        page.get_by_label("Name on card").fill(card["name"])
        run.screenshot("payment_filled_masked")  # proof the mask works: card fields are black boxes
        submit(run, "Start subscription")
        if run.path() != "/account":
            raise TransientError(f"payment not accepted: {error_text(run)}")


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
    if status != "active":
        raise PermanentError(f"cannot cancel an account in status '{status}'")
    if policy == "accept_offer" and run.page.locator("#discount").inner_text().strip() != "-":
        return status  # offer already accepted by an earlier attempt
    with run.step("start_cancel"):
        submit(run, "Cancel subscription")
        if run.page.locator("#retention-offer").count() == 0:
            raise TransientError("retention offer page did not appear")
    with run.step(f"retention_{policy}"):
        button = "Accept offer" if policy == "accept_offer" else "No thanks, cancel my subscription"
        submit(run, button)
    status = read_status(run)
    expected = "active" if policy == "accept_offer" else "cancelled"
    if status != expected:
        raise TransientError(f"after '{policy}' the status is '{status}', expected '{expected}'")
    return status


ACTIONS = {"activate": activate, "cancel": cancel}
