"""Inject faults from the command line: the same as ticking them on the admin page (http://127.0.0.1:8100/admin).

  python -m act.inject clean            # every provider behaves: no CAPTCHA, no renamed buttons, cards accepted
  python -m act.inject payment          # a monthly charge fails at the provider; nobody tells the robot
  python -m act.inject decline          # the provider refuses every card, then a charge fails
  python -m act.inject captcha          # CAPTCHA at login; a cancel must log in
  python -m act.inject rename           # renamed cancel buttons; a member cancels
  python -m act.inject unused           # a service looks unused: notice, then an automatic cancel
  python -m act.inject all              # all of the above at once, each on a different member
  --provider cinebox picks where; --no-follow returns at once instead of printing the terminal's lines here.
The faults themselves are in act/admin.py.
"""
import argparse
import os
import sys
import time

import httpx

from act.admin import FAULTS

TOWER = os.environ.get("CONTROL_TOWER_URL", "http://127.0.0.1:8100")
web = httpx.Client(base_url=TOWER, timeout=15)


def follow(ids: list[int], since: int, timeout_s: float) -> None:
    """Print the admin terminal's lines for these faults until each one is settled."""
    print("\nWatching (the same lines as the admin page's terminal; Ctrl+C stops watching, not the demo):")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        feed = web.get("/admin/api/feed", params={"since": since}).json()
        for e in feed["events"]:
            since = e["id"]
            if e["injection_id"] in ids or e["kind"] == "switch":
                print(f"  [{e['after_s'] if e['kind'] != 'switch' else 0:4d} s] {e['label']}: {e['text']}", flush=True)
        if not set(ids) & set(feed["open"]):
            return print("\nAll settled.")
        time.sleep(1)
    print("\nStill going: watch the admin page.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Inject faults into the running demo.")
    parser.add_argument("fault", choices=["clean", "all", *FAULTS])
    parser.add_argument("--provider", help="where the fault happens, e.g. cinebox")
    parser.add_argument("--no-follow", action="store_true", help="inject and return")
    parser.add_argument("--timeout", type=float, default=600, help="stop watching after this many seconds")
    args = parser.parse_args()
    try:
        since = max([e["id"] for e in web.get("/admin/api/feed").json()["events"]] or [0])
        r = web.post("/admin/api/inject", json={"fault": args.fault, "provider": args.provider})
    except httpx.HTTPError:
        sys.exit(f"the demo is not running at {TOWER}: start it with present.ps1 (or present.sh)")
    if r.status_code >= 400:
        sys.exit(f"not injected: {r.json().get('detail', r.text)}")
    result = r.json()
    for p in result.get("problems", []):
        print(f"  not injected: {p}")
    if args.fault == "clean":
        return print("  every provider behaves: no CAPTCHA, buttons as scripted, cards accepted")
    if args.no_follow:
        for e in web.get("/admin/api/feed", params={"since": since}).json()["events"]:
            print(f"  {e['label']}: {e['text']}")
        return
    follow(result["ids"], since, args.timeout)


if __name__ == "__main__":
    main()
