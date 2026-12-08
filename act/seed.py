"""Give a fresh system some existing members, by really ordering for them: same queue, same robot.

  python -m act.seed
No results are written by hand, so every number on the overview comes from a run you can open.
"""
import sys
import time
import uuid

from act import accounts, db
from act.config import PROVIDERS
from act.sandbox import provider_call

MEMBERS = {"Arun": ["streamly", "tunebox"], "Meera": ["streamly", "cinebox", "dailyread"], "Daniel": ["cinebox", "tunebox"]}


def main(timeout_s: int = 180) -> None:
    db.init()
    with db.open_db() as conn:
        if conn.execute("SELECT COUNT(*) FROM members").fetchone()[0]:
            sys.exit("there are members already, nothing added")
    for name, services in MEMBERS.items():
        with db.open_db() as conn:
            accounts.place_order(conn, str(uuid.uuid4()), name, services)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with db.open_db() as conn:
            states = [r["status"] for r in conn.execute("SELECT status FROM jobs WHERE action = 'activate'")]
        if "failed" in states:
            sys.exit("a setup failed, see the runner log")
        if set(states) == {"succeeded"}:
            # From now on Streamly protects its pages, as a big provider would.
            provider_call("streamly", "/admin/api/settings", {"captcha_signup": True, "captcha_login": True})
            return print(f"{len(MEMBERS)} members, {len(states)} of {len(states)} services set up at {len(PROVIDERS)} providers")
        time.sleep(1)
    sys.exit(f"setup did not finish in {timeout_s} s: {states}")


if __name__ == "__main__":
    main()
