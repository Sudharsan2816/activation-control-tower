"""Measure the whole product on a clean demo and write the numbers into README.md (between the results markers).

  bash scripts/measure.sh        # starts a clean demo, runs this, stops the demo. About 3 minutes.

Every scenario goes through the same doors a person uses: the order form, the sandbox, the member's buttons,
the operations console. The numbers are read back from the database afterwards, so they are the same numbers
the overview shows. Two stand-ins, both said in the output:
  - "a person approves" a renamed button: this script presses Approve, as the operator would.
  - a CAPTCHA is NEVER solved. The robot meets it, opens a hand-off, nobody answers, and the hand-off expires.
"""
import contextlib
import io
import os
import re
import statistics
import sys
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from act import db, heal, jobs, triage
from act.config import AUTO_CANCEL_NOTICE_S, CHECK_EVERY_S, PROVIDERS, WORKERS
from evals import run as evals

TOWER = os.environ.get("CONTROL_TOWER_URL", "http://127.0.0.1:8100")
README = Path(__file__).resolve().parent.parent / "README.md"
START, END = "<!-- results:start -->", "<!-- results:end -->"
NEW_MEMBERS = ["Asha", "Ben", "Chloe", "Dev", "Elena"]   # each orders all four services
web = httpx.Client(base_url=TOWER, timeout=10, follow_redirects=False)


# ---------- small helpers ----------

def q(sql: str, *args):
    with db.open_db() as conn:
        return conn.execute(sql, args).fetchall()


def one(sql: str, *args):
    rows = q(sql, *args)
    return rows[0][0] if rows else None


def wait(what: str, done, timeout_s: float = 120):
    """Poll until done() is true. On timeout stop with a clear message instead of reporting half a result."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if done():
            return
        time.sleep(1)
    sys.exit(f"timed out after {timeout_s:.0f} s waiting for: {what}")


def post(path: str, **form) -> httpx.Response:
    r = web.post(path, data=form)
    if r.status_code >= 400:
        sys.exit(f"POST {path} -> {r.status_code}: {r.text[:200]}")
    return r


def switch(provider: str, which: str, on: bool) -> None:
    post(f"/sandbox/{provider}/switch", which=which, on=int(on))


def accounts(provider: str, status: str = "active") -> list:
    return q("SELECT a.*, m.token FROM provider_accounts a JOIN members m ON m.id = a.member_id"
             " WHERE a.provider = ? AND a.status = ? ORDER BY a.id", provider, status)


def jobs_done(ids) -> bool:
    ids = list(ids)
    return bool(ids) and one(f"SELECT COUNT(*) FROM jobs WHERE id IN ({','.join('?' * len(ids))})"
                             " AND status IN ('succeeded', 'failed')", *ids) == len(ids)


def latest_job(account_id: int, action: str):
    return q("SELECT * FROM jobs WHERE account_id = ? AND action = ? ORDER BY rowid DESC LIMIT 1", account_id, action)[0]


def secs(values) -> str:
    values = [v for v in values if v is not None]
    if not values:
        return "-"
    return f"{statistics.median(values):.0f} s" if len(values) == 1 else \
        f"{statistics.median(values):.0f} s (max {max(values):.0f} s)"


def utc(stamp: str) -> float:
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()


def incident(account_id: int, after_id: int):
    rows = q("SELECT *, (julianday(resolved_at) - julianday(created_at)) * 86400 AS took FROM incidents"
             " WHERE account_id = ? AND id > ? ORDER BY id LIMIT 1", account_id, after_id)
    return rows[0] if rows else None


# ---------- the scenarios ----------

def setups() -> list[list[str]]:
    """New members order all four services. Streamly's signup CAPTCHA is off here: the CAPTCHA has its own scenario."""
    switch("streamly", "captcha_signup", False)
    for name in NEW_MEMBERS:
        post("/order", order_id=str(uuid.uuid4()), name=name, providers=list(PROVIDERS))
    wait("every setup to finish", lambda: one("SELECT COUNT(*) FROM jobs WHERE action = 'activate'"
                                              " AND status NOT IN ('succeeded', 'failed')") == 0, 240)
    switch("streamly", "captcha_signup", True)
    rows = []
    for p, cfg in PROVIDERS.items():
        done = q("SELECT j.status, (julianday(j.updated_at) - julianday(j.created_at)) * 86400 AS took FROM jobs j"
                 " JOIN provider_accounts a ON a.id = j.account_id WHERE j.action = 'activate' AND a.provider = ?", p)
        ok = [r["took"] for r in done if r["status"] == "succeeded"]
        how = "partner API" if cfg["adapter"] == "api" else "website"
        rows.append([cfg["name"], how, f"{len(ok)} of {len(done)}", secs(ok)])
    return rows


def failed_charges() -> list[str]:
    """The provider fails a monthly charge. Nobody tells the robot: its scheduled check has to find it."""
    picked = [a for p in PROVIDERS for a in accounts(p)[:2]]
    before = {a["id"]: one("SELECT COALESCE(MAX(id), 0) FROM incidents WHERE account_id = ?", a["id"]) for a in picked}
    failed_at = time.time()
    for a in picked:
        post("/sandbox/fail-payment", account_id=a["id"])

    def settled():
        found = [incident(a["id"], before[a["id"]]) for a in picked]
        return all(i and i["status"] in ("verified", "needs_person", "closed") for i in found)
    wait("every failed charge to be found and settled", settled, CHECK_EVERY_S * 2 + 120)
    found = [incident(a["id"], before[a["id"]]) for a in picked]
    found_after = [utc(i["created_at"]) - failed_at for i in found]
    verified = [i for i in found if i["status"] == "verified"]
    by_robot = sum(i["source"] == "robot" for i in found)
    return [f"{len(picked)} charges failed at the provider (2 per service)",
            f"found by the robot's scheduled check: **{by_robot} of {len(picked)}**, after {secs([max(0, s) for s in found_after])}"
            f"; checks run every {CHECK_EVERY_S} s here",
            f"**verified fixed** (a new card, then a separate check read *active*): **{len(verified)} of {len(picked)}**,"
            f" {secs([i['took'] for i in verified])} from found to verified"]


def refused_cards() -> list[str]:
    """The provider refuses every card. The robot may try ONE new card per problem, then a person decides."""
    switch("cinebox", "decline_cards", True)
    picked = accounts("cinebox")[2:4]
    before = {a["id"]: one("SELECT COALESCE(MAX(id), 0) FROM incidents WHERE account_id = ?", a["id"]) for a in picked}
    for a in picked:
        post("/sandbox/fail-payment", account_id=a["id"])
    wait("the refused cards to reach a person", lambda: all(
        (i := incident(a["id"], before[a["id"]])) and i["status"] == "needs_person" for a in picked), CHECK_EVERY_S * 2 + 120)
    found = [incident(a["id"], before[a["id"]]) for a in picked]
    cards = [one("SELECT COUNT(*) FROM jobs WHERE account_id = ? AND action = 'fix_payment' AND created_at >= ?",
                 i["account_id"], i["created_at"]) for i in found]
    told_fixed = sum(bool(q("SELECT 1 FROM incident_events WHERE incident_id = ? AND text LIKE 'Checked again:%active%'",
                            i["id"])) for i in found)
    # The person's part: the provider takes cards again, and they press "Try another new card".
    switch("cinebox", "decline_cards", False)
    for i in found:
        post(f"/ops/problems/{i['id']}/do", action="fix_payment")
    wait("the second card to be verified", lambda: all(
        one("SELECT status FROM incidents WHERE id = ?", i["id"]) == "verified" for i in found))
    return [f"{len(picked)} Cinebox charges failed while Cinebox refused every card",
            f"new cards the robot tried on its own: **{', '.join(map(str, cards))}** (one per problem, by design)",
            f"handed to a person instead of retrying: **{len(found)} of {len(found)}**; members told \"fixed\" meanwhile: **{told_fixed}**",
            f"after a person pressed *Try another new card* (provider fixed): verified **{len(found)} of {len(found)}**"]


def captchas(streamly: list) -> list[list[str]]:
    """Streamly's login CAPTCHA is on. Cancel with the saved login, and with a new browser that must log in.
    Nobody solves the CAPTCHA: the hand-off expires, which is the honest outcome when no person answers."""
    switch("streamly", "captcha_login", True)   # a clean demo starts with it off
    saved, fresh = streamly[:2], streamly[2:4]
    ids = []
    for a in saved:
        post(f"/my/{a['token']}/{a['id']}/cancel", policy="cancel")
        ids.append(latest_job(a["id"], "cancel")["id"])
    with db.open_db() as conn:
        for a in fresh:
            ids.append(jobs.request(conn, a["id"], "cancel", {"retention": "cancel", "fresh_session": True})[0]["id"])
    wait("the CAPTCHA scenario to finish", lambda: jobs_done(ids), 180)
    rows = []
    for label, group in (("saved login", ids[:2]), ("new browser, must log in", ids[2:])):
        marks = ",".join("?" * len(group))
        walls = one(f"SELECT COUNT(DISTINCT job_id) FROM job_attempts WHERE job_id IN ({marks}) AND captcha_walls > 0", *group)
        ok = one(f"SELECT COUNT(*) FROM jobs WHERE id IN ({marks}) AND status = 'succeeded'", *group)
        hand = one(f"SELECT COUNT(*) FROM handoffs WHERE kind = 'captcha' AND job_id IN ({marks})", *group)
        rows.append([f"Streamly cancel, {label}", str(len(group)), f"{walls} of {len(group)}", str(hand), f"{ok} of {len(group)}"])
    return rows


def renamed_buttons(streamly: list) -> list[str]:
    """Streamly renames its cancel buttons. The first cancel asks a person; the approved name is reused after that."""
    switch("streamly", "redesign", True)
    first, rest = streamly[0], streamly[1:3]
    post(f"/my/{first['token']}/{first['id']}/cancel", policy="cancel")
    job = latest_job(first["id"], "cancel")["id"]
    wait("the repair hand-off", lambda: q("SELECT 1 FROM handoffs WHERE job_id = ? AND kind = 'repair'", job), 60)
    h = q("SELECT h.id, r.proposed, r.source FROM handoffs h JOIN repairs r ON r.handoff_id = h.id WHERE h.job_id = ?", job)[0]
    post(f"/handoffs/{h['id']}/decision", answer="approve")      # stands in for the operator's click
    wait("the first renamed-button cancel", lambda: jobs_done([job]), 90)
    later = []
    for a in rest:
        post(f"/my/{a['token']}/{a['id']}/cancel", policy="cancel")
        later.append(latest_job(a["id"], "cancel")["id"])
    wait("the later cancels", lambda: jobs_done(later), 90)
    marks = ",".join("?" * len(later))
    later_hand = one(f"SELECT COUNT(*) FROM handoffs WHERE job_id IN ({marks})", *later)
    ok = one(f"SELECT COUNT(*) FROM jobs WHERE id IN ({marks}, ?) AND status = 'succeeded' AND result = 'cancelled'", *later, job)
    switch("streamly", "redesign", False)
    return [f"proposed for the first cancel: \"{h['proposed']}\" by the {h['source']}; approved by a person (this script)",
            f"later cancels on the same page: **{len(later)}**, hand-offs needed: **{later_hand}**",
            f"cancels confirmed by Streamly: **{ok} of {len(later) + 1}**"]


def auto_cancels() -> list[str]:
    """Three services marked unused. One member presses Keep active; the other two run out of notice."""
    untouched = lambda p: [a for a in accounts(p) if not q("SELECT 1 FROM incidents WHERE account_id = ?", a["id"])]
    picked = [untouched(p)[0] for p in ("cinebox", "dailyread", "tunebox")]
    for a in picked:
        post("/sandbox/mark-unused", account_id=a["id"])
    kept = picked[0]
    post(f"/my/{kept['token']}/{kept['id']}/keep")
    ran_out = picked[1:]
    wait("the notices to run out and the cancels to be confirmed", lambda: all(
        one("SELECT status FROM auto_cancels WHERE account_id = ? ORDER BY id DESC LIMIT 1", a["id"]) in ("cancelled", "failed")
        for a in ran_out), AUTO_CANCEL_NOTICE_S + 120)
    plans = {a["id"]: q("SELECT * FROM auto_cancels WHERE account_id = ? ORDER BY id DESC LIMIT 1", a["id"])[0] for a in picked}
    confirmed = sum(plans[a["id"]]["status"] == "cancelled" and one(
        "SELECT result FROM jobs WHERE id = ?", plans[a["id"]]["check_job_id"]) == "cancelled" for a in ran_out)
    kept_jobs = one("SELECT COUNT(*) FROM jobs WHERE account_id = ? AND action = 'cancel'", kept["id"])
    early = sum(one("SELECT COUNT(*) FROM jobs WHERE id = ? AND created_at < ?", plans[a["id"]]["job_id"],
                    plans[a["id"]]["cancel_at"]) for a in ran_out)
    names = lambda group: ", ".join(PROVIDERS[a["provider"]]["name"] for a in group)
    return [f"marked unused: {len(picked)} ({names(picked)}), notice {AUTO_CANCEL_NOTICE_S} s here (7 days by default)",
            f"Keep active pressed ({names([kept])}): cancel jobs started: **{kept_jobs}**",
            f"notice ran out ({names(ran_out)}): cancelled and confirmed by a separate check: **{confirmed} of {len(ran_out)}**;"
            f" cancels started before the notice ended: **{early}**"]


def offline_evals() -> list[list[str]]:
    with contextlib.redirect_stdout(io.StringIO()):
        r = evals.repair(heal.match_offline)
        t = evals.sort_messages(triage.by_rules)
    return [["Renamed buttons (offline rules)", str(sum(r.values())), str(r["right"]), str(r["no proposal"]), f"**{r['wrong']}**"],
            ["Members' messages (offline rules)", str(sum(t.values())), str(t["right"]), "-", str(t["wrong"])]]


# ---------- report ----------

def table(head: list[str], rows: list[list[str]]) -> str:
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(r) + " |" for r in rows])


def bullets(lines: list[str]) -> str:
    return "\n".join(f"- {line}" for line in lines)


def main() -> None:
    if one("SELECT COUNT(*) FROM members") is None:
        sys.exit("no demo database: run this through scripts/measure.sh")
    started = time.monotonic()
    print("1/6 setups"); setup_rows = setups()
    streamly = accounts("streamly")
    print("2/6 failed charges"); charge_lines = failed_charges()
    print("3/6 refused cards"); card_lines = refused_cards()
    print("4/6 CAPTCHA (never solved; the hand-offs expire)"); captcha_rows = captchas(streamly[:4])
    print("5/6 renamed buttons"); rename_lines = renamed_buttons(streamly[4:7])
    print("6/6 automatic cancellation"); auto_lines = auto_cancels()
    took = time.monotonic() - started

    report = f"""{START}
Measured on {date.today():%d %B %Y} by `bash scripts/measure.sh`, in {took / 60:.0f} minutes, on one laptop against the
**simulated** providers ({len(NEW_MEMBERS) + 3} members, {WORKERS} workers). The scenarios are the demo's, run through the same
pages a person uses. The seconds are not comparable to real sites; the counts are the point.

**Setting up services**

{table(["Service", "How", "Set up", "Median time"], setup_rows)}

**A monthly charge fails** (the provider is changed, the robot is not told)

{bullets(charge_lines)}

**The provider refuses every card**

{bullets(card_lines)}

**CAPTCHA** (login CAPTCHA on; nobody solves it, so a hand-off waits and then expires)

{table(["Run", "Runs", "Met a CAPTCHA", "Hand-offs", "Finished"], captcha_rows)}

**The provider renames its cancel buttons**

{bullets(rename_lines)}

**Automatic cancellation**

{bullets(auto_lines)}

**AI decisions** (`python -m evals.run`; add `--model` to score Claude or Groq on the same cases)

{table(["Cases", "Total", "Right", "No proposal", "Wrong"], offline_evals())}
{END}"""
    print("\n" + report)
    text = README.read_text(encoding="utf-8")
    if START not in text or END not in text:
        sys.exit("README.md has no results markers; the report is printed above")
    README.write_text(re.sub(re.escape(START) + ".*?" + re.escape(END), lambda _: report, text, flags=re.S), encoding="utf-8")
    print("\nREADME.md updated")


if __name__ == "__main__":
    main()
