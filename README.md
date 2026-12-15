# Activation Control Tower

A working product that **sets up, watches, repairs and cancels subscriptions** at providers you don't control.
Members order a bundle and follow it live. A robot does the work through websites (Playwright) or partner APIs.
The team sees every run step by step, and is asked for help only when a person is really needed.

> **Ground rule.** This project never defeats CAPTCHAs: no solving services, no reading challenge images, no
> fingerprint spoofing, no proxy rotation. The robot only *detects* a wall, pauses, and a **person** solves it.
> Everything runs against **simulated providers built in this repo** (Streamly, Tunebox, Cinebox, Dailyread), never real ones.

Built by Sudharsan V S, with Claude as a pair programmer.

## Run it (Linux)

```bash
bash scripts/setup.sh      # once: venv, packages, Chromium, dev.env with random secrets
bash scripts/present.sh    # a clean system with three members, each really set up by the robot
bash scripts/measure.sh    # optional: run every scenario and rewrite the Results section (about 3 minutes)
```

| Open | What it is |
|---|---|
| http://127.0.0.1:8100/ | **Member site.** Pick services, watch the setup, get sign-in details, report a problem, cancel |
| http://127.0.0.1:8100/ops | **Operations.** Measured results, every run with its pictures, problems, hand-offs |
| http://127.0.0.1:8100/sandbox | **Sandbox.** Plays the providers: fail a payment, refuse cards, rename buttons, turn on CAPTCHAs |
| http://127.0.0.1:8100/admin | **Admin.** Tick the faults and CAPTCHAs to inject, and watch a terminal of what the robot detects |

`present.sh --watch` shows the robot's browser, slowed down. `present.sh stop` stops everything.
`start.sh` / `stop.sh` run the same product on ports 8000-8004 and keep the data in `data/`.

## What it solves

| Problem | What the product does |
|---|---|
| "Where is my order?" | The member sees each setup step live. The expected time is the measured median of recent setups |
| "You said it was fixed" | A problem is **verified** only when a separate check reads the right status from the provider. A repair that merely ran without errors does not count |
| A monthly charge fails and the service stops | Every live account is checked on a schedule. The robot finds the failure, saves a new virtual card **once**, and checks again. If that doesn't hold, a person takes over |
| "Did it really cancel?" | It shows as cancelled only after the provider says so, with a picture of the provider's own page |
| Cancelling services the member doesn't use | A notice first, with a **Keep active** button; then the ordinary cancel job; then a **separate** check must read "cancelled" on the provider's page. The member sees every step in a log (`act/autocancel.py`) |
| CAPTCHA at signup or login | Keep the browser open, let a person solve it in a live view, continue in the same browser. Saved logins make them rarer |
| The provider renames a button | Claude picks one button from the page, code checks it is there, a person approves it, later runs reuse it |
| A crash in the middle | Flows are **state-driven**: each attempt asks the provider where the account stands and does only the missing steps |
| Double clicks and retries | Idempotency keys on orders and jobs, and one job at a time per account |
| Failures nobody hears about | A failed job and its problem record are saved in one transaction |
| Secrets | Encrypted vault, referenced by name. Card and password fields are blacked out in every picture. Numbers and emails are removed from members' messages before they are stored |

## Where AI is used, and where it isn't

The normal path is a script: fast, cheap, the same every time. A model makes two small decisions, both with structured output:
which button replaced a renamed one (`act/heal.py`), and what a member's message is about (`act/triage.py`). Neither can click, pay,
cancel or close anything by itself. With `ANTHROPIC_API_KEY` (Claude) or `GROQ_API_KEY` (Groq, `openai/gpt-oss-20b`) in `dev.env` a model decides. Without a key, simple offline rules do, and the page says which.

```bash
python -m evals.run            # the offline rules: 12 renamed buttons, 16 messages
python -m evals.run --model    # the same cases with the model: Claude if ANTHROPIC_API_KEY, else Groq if GROQ_API_KEY
```

The scores are under [Results](#results). The offline rules pick a wrong button in a third of the cases, which is why a person approves every repair.

## Results

Every number below is measured, not typed: `bash scripts/measure.sh` runs the demo's scenarios on a clean system and rewrites this section.

<!-- results:start -->
Measured on 14 December 2026 by `bash scripts/measure.sh`, in 2 minutes, on one laptop against the
**simulated** providers (8 members, 4 workers). The scenarios are the demo's, run through the same
pages a person uses. The seconds are not comparable to real sites; the counts are the point.

**Setting up services**

| Service | How | Set up | Median time |
|---|---|---|---|
| Streamly | website | 7 of 7 | 3 s (max 9 s) |
| Tunebox | partner API | 7 of 7 | 3 s (max 8 s) |
| Cinebox | website | 7 of 7 | 5 s (max 10 s) |
| Dailyread | website | 6 of 6 | 6 s (max 10 s) |

**A monthly charge fails** (the provider is changed, the robot is not told)

- 8 charges failed at the provider (2 per service)
- found by the robot's scheduled check: **8 of 8**, after 20 s (max 25 s); checks run every 30 s here
- **verified fixed** (a new card, then a separate check read *active*): **8 of 8**, 1 s (max 2 s) from found to verified

**The provider refuses every card**

- 2 Cinebox charges failed while Cinebox refused every card
- new cards the robot tried on its own: **1, 1** (one per problem, by design)
- handed to a person instead of retrying: **2 of 2**; members told "fixed" meanwhile: **0**
- after a person pressed *Try another new card* (provider fixed): verified **2 of 2**

**CAPTCHA** (login CAPTCHA on; nobody solves it, so a hand-off waits and then expires)

| Run | Runs | Met a CAPTCHA | Hand-offs | Finished |
|---|---|---|---|---|
| Streamly cancel, saved login | 2 | 0 of 2 | 0 | 2 of 2 |
| Streamly cancel, new browser, must log in | 2 | 2 of 2 | 2 | 0 of 2 |

**The provider renames its cancel buttons**

- proposed for the first cancel: "Continue to cancel" by the offline word matcher (no LLM); approved by a person (this script)
- later cancels on the same page: **2**, hand-offs needed: **0**
- cancels confirmed by Streamly: **3 of 3**

**Automatic cancellation**

- marked unused: 3 (Cinebox, Dailyread, Tunebox), notice 15 s here (7 days by default)
- Keep active pressed (Cinebox): cancel jobs started: **0**
- notice ran out (Dailyread, Tunebox): cancelled and confirmed by a separate check: **2 of 2**; cancels started before the notice ended: **0**

**AI decisions** (`python -m evals.run`; add `--model` to score Claude or Groq on the same cases)

| Cases | Total | Right | No proposal | Wrong |
|---|---|---|---|---|
| Renamed buttons (offline rules) | 12 | 4 | 4 | **4** |
| Members' messages (offline rules) | 16 | 11 | - | 5 |
<!-- results:end -->

## Layout

```
act/member.py    member site and portal         act/runner.py   4 workers, retries, schedules the checks
act/ops.py       operations console             act/flows.py    Playwright: activate, cancel, check, fix_payment
act/sandbox.py   plays the providers            act/partner.py  the same four actions over a partner API
act/care.py      problems: found -> verified    act/jobs.py     idempotent jobs, atomic claim, limits, backoff
act/autocancel.py  notice -> cancel -> confirmed act/mcp_server.py  MCP tools: AI clients read and ask, people approve
act/heal.py      renamed buttons                act/handoff.py  pause, live view, resume
act/admin.py     faults to inject, terminal     act/inject.py   the same from the command line
act/triage.py    sorts members' messages        act/inbox.py    signed code webhooks, each code used once
act/server.py    web app, webhook, live view    act/vault.py    encrypted secrets
providers/       the simulated providers        evals/ tests/   evaluation cases, 72 tests (pytest -q)
```

## Honest limits (what I'd change for production)

- **The numbers come from simulated providers on one machine.** Real sites are slower and break in more ways.
- **No staff login.** The operations console and the live view need authentication and an audit log. The member portal is protected only by its secret link.
- **SQLite and one runner process.** A run waiting for a person holds one of four workers. Production: Postgres, leases and heartbeats, hosted browsers.
- **Nobody is paged.** Problems show in the console. I would send them to Slack or an on-call tool.
- **Nothing measures usage yet.** Automatic cancellation starts from a sandbox button. The notice, the cancel and the proof are real; the signal is not. There is no undo window either.
- **No real card issuer or billing.** The virtual cards are fake, and members are not charged.
- **A cancelled service can't be ordered again** by the same member yet.
- **Page repair covers renamed buttons only**, and an approved name can't be undone from the UI.
- **The evaluation set is small and I wrote it myself.** Real cases should come from real failures.
- **Vault key in an env file.** Production: a cloud KMS with key rotation.
