# Activation Control Tower

A small demo of how a subscription company can automate account setup and
cancellation on provider websites **reliably**: idempotent jobs, signed webhooks
for verification codes, a fast human hand-off when a CAPTCHA appears, session
reuse to see fewer CAPTCHAs, and a partner-API path that needs no browser.

**Ground rule:** this project never defeats CAPTCHAs: no solving services, no
reading challenge images, no fingerprint spoofing, no proxy rotation. A person
solves the CAPTCHA; the automation pauses and resumes. Everything runs against
**fake provider sites built in this repo**, never real ones.

Built by Sudharsan V S, with Claude as a pair programmer.

## Status
- [x] Stage 1: fake providers (Streamly, Tunebox) with CAPTCHA switches and a partner API; control tower schema
- [x] Stage 2: job runner, signed verification-code webhook, idempotent jobs, vault
- [x] Stage 3: CAPTCHA detection -> pause -> live-view hand-off -> resume
- [x] Stage 4: session reuse, per-provider limits, CAPTCHA metrics dashboard
- [ ] Stage 5: partner-API adapter, demo script

## Run (Linux)
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp dev.env.example dev.env      # then put random values in it
set -a; source dev.env; set +a
python -m act.db                # creates data/control_tower.sqlite3
uvicorn providers.streamly:app --port 8001   # terminal 1
uvicorn providers.tunebox:app  --port 8002   # terminal 2
pytest -q
```
Admin pages: http://127.0.0.1:8001/admin and http://127.0.0.1:8002/admin
