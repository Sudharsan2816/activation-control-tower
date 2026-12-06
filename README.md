# Activation Control Tower

A small working model of how a subscription company can automate **account setup and
cancellation** on provider websites reliably: idempotent jobs, signed webhooks for
verification codes, a fast **human hand-off when a CAPTCHA appears**, session reuse so
CAPTCHAs appear less often, and a **partner-API path** that needs no browser at all.

> **Ground rule.** This project never defeats CAPTCHAs: no solving services, no reading
> challenge images, no fingerprint spoofing, no proxy rotation. The robot only *detects*
> a wall, pauses, and a **person** solves it. Everything runs against **fake provider sites
> built in this repo** (Streamly, Tunebox), never real ones.

Built by Sudharsan V S, with Claude as a pair programmer.

## What it shows

| Problem | What the code does |
|---|---|
| CAPTCHA at signup/login | Detect the wall, keep the same browser open, put a hand-off in a queue; a person solves it in a **live view**; the job resumes in that browser |
| Fewer CAPTCHAs | Save the login (`storage_state`) after activation and reuse it for cancel; per-provider concurrency limit; CAPTCHA rate measured per provider x action x new/reused session |
| Long-term fix | Provider adapters: `browser` (Playwright) or `api` (partner API with `Idempotency-Key`) |
| Verification codes | Provider "emails" arrive as **HMAC-signed webhooks** (timestamp checked); deduped by message id; each code claimed by exactly one job (one atomic UPDATE) |
| No duplicate accounts or charges | One job per idempotency key; **state-driven flows**: every attempt reads the account's real status from the provider and only does the missing steps |
| Failures | Transient (retry with exponential backoff + jitter, capped at 3) vs permanent (fail, a person looks) vs needs-a-human (hand-off) |
| Secrets | Passwords and cards encrypted in a vault, referenced **by name**; `Secret` never prints its value; card/password fields masked in every screenshot and live-view frame |
| Debuggability | Trace id on every log line; every step recorded with a masked screenshot; dashboard per job |

## Measured in the demo run

| provider | action | session | CAPTCHA rate |
|---|---|---|---|
| streamly | cancel | new browser | 100% (1/1) |
| streamly | cancel | **reused session** | **0%** (0/1) |
| tunebox | activate | **partner API** | **0%** (0/1) |

Average time for a person to solve a hand-off: ~8 s. (Tiny sample: a demo, not a benchmark.)

## Layout

```
providers/          the FAKE providers (FastAPI): signup -> code -> plan -> card -> active,
                    login, cancel + retention offer, admin CAPTCHA switches, partner API
act/server.py       control tower web app: code webhook, hand-off queue + live view
act/members.py      operator page: add members, Activate / Cancel buttons, CAPTCHA switches
act/ui.py           shared layout and styles for all pages
act/runner.py       takes jobs, runs the browser or API adapter, retries, hand-offs, saves sessions
act/flows.py        Playwright flows (state-driven): activate, cancel
act/partner.py      partner-API adapter
act/jobs.py         idempotent jobs, atomic claim with per-provider limits, backoff
act/inbox.py        verify HMAC, dedupe, claim codes
act/handoff.py      pause / live-view frames / apply the person's clicks / resume
act/vault.py        encrypted secrets by name
act/dashboard.py    success rate, CAPTCHA rate, hand-off times, per-job traces
```

## Run (Linux)

```bash
bash scripts/setup.sh      # venv, packages, Chromium, dev.env with random secrets
bash scripts/start.sh      # control tower UI, both fake providers and the robot (runner)
#   open http://127.0.0.1:8000/  -> Members & jobs: add a member, Activate / Cancel,
#   toggle the CAPTCHA switches; Hand-offs: solve a wall in the live view; Dashboard: the numbers
bash scripts/stop.sh
bash scripts/demo.sh       # (alternative) the scripted 3-minute demo in the terminal
pytest -q                  # 19 tests
```

## Honest limits (what I'd change for production)

- **One runner, SQLite.** A job waiting for a person holds the runner. Production: Postgres,
  several workers with leases + heartbeats, and remote browsers (e.g. a hosted browser service
  with its own live view) so a waiting job doesn't hold a worker.
- **Live view is screenshot polling** (about 1 frame/s) and has **no login**. Production: auth for
  support agents (or a signed one-time link for the member) and an audit log of who solved what.
- **Verification code** is sent as a field in the webhook; a real inbox would parse the email.
- **Vault key in an env file.** Production: a cloud KMS / secrets manager, key rotation.
- **Playwright traces are not kept**, because they would record typed secrets.
- **No LLM yet.** Planned: when a provider redesigns a page and a scripted step breaks, an LLM
  proposes one action at a time as schema-validated JSON, seeing the accessibility snapshot and
  only the *names* of secrets, never their values.
