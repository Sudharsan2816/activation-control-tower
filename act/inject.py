"""Inject faults into a running demo, to show that the robot DETECTS them by itself.

  python -m act.inject clean            # every provider behaves: no CAPTCHA, no renamed buttons, cards accepted
  python -m act.inject payment          # a monthly charge fails at the provider; nobody tells the robot
  python -m act.inject decline          # Cinebox refuses every card, then a Cinebox charge fails
  python -m act.inject captcha          # Streamly puts a CAPTCHA wall on login; a cancel must log in
  python -m act.inject rename           # Streamly renames its cancel buttons; a cancel runs into them
  python -m act.inject unused           # a service looks unused: notice, then an automatic cancel
  python -m act.inject all              # all of the above at once, each on a different member
  add --no-follow to return at once instead of printing what the robot finds, as it finds it

Every fault goes through the same doors a person uses (the sandbox page, the member's buttons). The robot is
never told: it has to find each one through its own checks. The CAPTCHA is never solved by code: a person
solves it in Ops -> Hand-offs. A renamed button is approved by a person there too.
"""
import argparse
import os
import sys
import time

import httpx

from act import db, jobs
from act.config import CHECK_EVERY_S, PROVIDERS

TOWER = os.environ.get("CONTROL_TOWER_URL", "http://127.0.0.1:8100")
web = httpx.Client(base_url=TOWER, timeout=10, follow_redirects=False)
SWITCHES = ("captcha_signup", "captcha_login", "redesign", "decline_cards")
taken: set[int] = set()   # accounts already used by an earlier fault in this run


def q(sql: str, *args):
    with db.open_db() as conn:
        return conn.execute(sql, args).fetchall()


def post(path: str, **form) -> None:
    r = web.post(path, data=form)
    if r.status_code >= 400:
        sys.exit(f"POST {path} -> {r.status_code}: {r.text[:200]}")


def switch(provider: str, which: str, on: bool) -> None:
    post(f"/sandbox/{provider}/switch", which=which, on=int(on))


def pick(provider: str):
    """An active account with nothing going on: no job running, no open problem, no cancel notice."""
    for a in q("SELECT a.*, m.full_name, m.token FROM provider_accounts a JOIN members m ON m.id = a.member_id"
               " WHERE a.provider = ? AND a.status = 'active' ORDER BY a.id", provider):
        busy = q("SELECT 1 FROM jobs WHERE account_id = ? AND status NOT IN ('succeeded', 'failed')"
                 " UNION SELECT 1 FROM incidents WHERE account_id = ? AND status NOT IN ('verified', 'closed')"
                 " UNION SELECT 1 FROM auto_cancels WHERE account_id = ? AND status IN ('notified', 'cancelling', 'verifying')",
                 a["id"], a["id"], a["id"])
        if not busy and a["id"] not in taken:
            taken.add(a["id"])
            return a
    sys.exit(f"no free active {PROVIDERS[provider]['name']} account: order one on the member site, then try again")


def who(a) -> str:
    return f"{a['full_name']}'s {PROVIDERS[a['provider']]['name']}"


def last_id(table: str, account_id: int) -> int:
    return q(f"SELECT COALESCE(MAX(id), 0) FROM {table} WHERE account_id = ?", account_id)[0][0]


# Each fault returns a Watch: a label, and a function that says where the robot is with it (and whether it's settled).

class Watch:
    def __init__(self, label: str, state):
        self.label, self.state, self.last, self.done = label, state, None, False


def problem_state(account_id: int, after: int):
    rows = q("SELECT status, source FROM incidents WHERE account_id = ? AND id > ? ORDER BY id LIMIT 1", account_id, after)
    if not rows:
        return "not found yet (the robot checks every account on a schedule)", False
    i = rows[0]
    text = {"checking": "FOUND by the robot's own check, checking", "fixing": "FOUND, saving a new card",
            "verifying": "card saved, a separate check is reading the status",
            "needs_person": "HANDED TO A PERSON (see Ops -> Problems) instead of looping",
            "verified": "VERIFIED fixed: a separate check read 'active'", "closed": "closed"}.get(i["status"], i["status"])
    return f"{text} (found by: {i['source']})", i["status"] in ("verified", "needs_person", "closed")


def job_state(job_id: str, kind: str):
    j = q("SELECT status, result, last_error FROM jobs WHERE id = ?", job_id)[0]
    h = q("SELECT h.status, r.proposed, r.source FROM handoffs h LEFT JOIN repairs r ON r.handoff_id = h.id"
          " WHERE h.job_id = ? AND h.kind = ? ORDER BY h.id DESC LIMIT 1", job_id, kind)
    if j["status"] in ("succeeded", "failed"):
        return f"job {j['status']}: {j['result'] or j['last_error']}", True
    if h and h[0]["status"] == "open":
        if kind == "repair":
            return (f"DETECTED renamed button; '{h[0]['proposed']}' proposed by the {h[0]['source']},"
                    " waiting for a person to approve (Ops -> Hand-offs)"), False
        return "DETECTED CAPTCHA wall: paused, waiting for a PERSON to solve it (Ops -> Hand-offs, live view)", False
    return f"job {j['status'].replace('_', ' ')}", False


def fault_payment(provider: str = "dailyread") -> Watch:
    a = pick(provider)
    after = last_id("incidents", a["id"])
    post("/sandbox/fail-payment", account_id=a["id"])
    print(f"  injected: {who(a)}: the provider failed the monthly charge and paused the service")
    return Watch(f"failed charge, {who(a)}", lambda: problem_state(a["id"], after))


def fault_decline() -> Watch:
    switch("cinebox", "decline_cards", True)
    a = pick("cinebox")
    after = last_id("incidents", a["id"])
    post("/sandbox/fail-payment", account_id=a["id"])
    print(f"  injected: Cinebox refuses every card, and {who(a)}'s charge failed")
    print("            the robot may try ONE new card, then must hand it to a person."
          " To finish: Sandbox -> Refuses every card = Off, then Ops -> Problems -> Try another new card")
    return Watch(f"refused cards, {who(a)}", lambda: problem_state(a["id"], after))


def fault_captcha() -> Watch:
    switch("streamly", "captcha_signup", True)
    switch("streamly", "captcha_login", True)
    a = pick("streamly")
    with db.open_db() as conn:   # a new browser without the saved login, so it must log in and meet the wall
        job = jobs.request(conn, a["id"], "cancel", {"retention": "cancel", "fresh_session": True})[0]
    print(f"  injected: Streamly CAPTCHA on at signup and login; cancelling {who(a)} in a new browser that must log in")
    return Watch(f"CAPTCHA, {who(a)} cancel", lambda: job_state(job["id"], "captcha"))


def fault_rename() -> Watch:
    switch("streamly", "redesign", True)
    a = pick("streamly")
    post(f"/my/{a['token']}/{a['id']}/cancel", policy="cancel")
    job = q("SELECT id FROM jobs WHERE account_id = ? AND action = 'cancel' ORDER BY rowid DESC LIMIT 1", a["id"])[0]
    print(f"  injected: Streamly renamed its cancel buttons; {a['full_name']} pressed Cancel on {PROVIDERS['streamly']['name']}")
    return Watch(f"renamed buttons, {who(a)} cancel", lambda: job_state(job["id"], "repair"))


def fault_unused(provider: str = "tunebox") -> Watch:
    a = pick(provider)
    after = last_id("auto_cancels", a["id"])
    post("/sandbox/mark-unused", account_id=a["id"])
    print(f"  injected: {who(a)} looks unused; the member gets a notice with a Keep active button")

    def state():
        rows = q("SELECT status FROM auto_cancels WHERE account_id = ? AND id > ? ORDER BY id LIMIT 1", a["id"], after)
        s = rows[0]["status"] if rows else "not started"
        text = {"notified": "notice sent, waiting for it to run out (or Keep active)", "kept": "member pressed Keep active",
                "cancelling": "notice ran out, cancelling", "verifying": "cancelled, a separate check is reading the provider",
                "cancelled": "CANCELLED and confirmed by a separate check"}.get(s, s)
        return text, s in ("kept", "cancelled", "failed", "skipped")
    return Watch(f"unused service, {who(a)}", state)


def clean() -> None:
    for name, p in PROVIDERS.items():
        for which in SWITCHES:
            if p["adapter"] == "browser" or which == "decline_cards":
                switch(name, which, False)
    print("  every provider behaves: no CAPTCHA, buttons as scripted, cards accepted")


FAULTS = {"payment": fault_payment, "decline": fault_decline, "captcha": fault_captcha,
          "rename": fault_rename, "unused": fault_unused}


def follow(watches: list[Watch], timeout_s: float) -> None:
    """Print each change as the robot finds and handles the faults, with the seconds since injection."""
    print(f"\nWatching (the robot checks each account every {CHECK_EVERY_S} s; Ctrl+C stops watching, not the demo):")
    started, deadline = time.monotonic(), time.monotonic() + timeout_s
    while time.monotonic() < deadline and not all(w.done for w in watches):
        for w in watches:
            if w.done:
                continue
            text, w.done = w.state()
            if text != w.last:
                print(f"  [{time.monotonic() - started:4.0f} s] {w.label}: {text}", flush=True)
                w.last = text
        time.sleep(1)
    left = [w.label for w in watches if not w.done]
    print("\nAll settled." if not left else f"\nStill going (watch the pages): {', '.join(left)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Inject faults into the running demo.")
    parser.add_argument("fault", choices=["clean", "all", *FAULTS])
    parser.add_argument("--provider", choices=list(PROVIDERS), help="for 'payment' and 'unused': whose service")
    parser.add_argument("--no-follow", action="store_true", help="inject and return; don't print what the robot finds")
    parser.add_argument("--timeout", type=float, default=600, help="stop watching after this many seconds")
    args = parser.parse_args()
    try:
        web.get("/sandbox").raise_for_status()
    except httpx.HTTPError:
        sys.exit(f"the demo is not running at {TOWER}: start it with present.ps1 (or present.sh)")
    if args.fault == "clean":
        return clean()
    names = list(FAULTS) if args.fault == "all" else [args.fault]
    watches = []
    for name in names:
        extra = {"provider": args.provider} if args.provider and name in ("payment", "unused") else {}
        watches.append(FAULTS[name](**extra))
    if not args.no_follow:
        follow(watches, args.timeout)


if __name__ == "__main__":
    main()
