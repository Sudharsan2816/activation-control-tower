#!/usr/bin/env bash
# The 3-minute demo, step by step. Press Enter to go on. Run it from the project folder:
#   bash scripts/demo.sh
# Keep two Chrome tabs open: http://127.0.0.1:8000/ (dashboard) and http://127.0.0.1:8000/handoffs
set -euo pipefail
cd "$(dirname "$0")/.."

step() { echo; echo "=== $1"; echo "    SAY: $2"; read -rp "    [Enter to run] " _; }
switch() { curl -s -X POST "http://127.0.0.1:8001/admin/api/settings" \
           -H 'content-type: application/json' -d "$1" > /dev/null; }
wait_for() {  # wait_for <account_id> <action>: block until that job finished, then print the result
  python - "$1" "$2" <<'PY'
import sys, time
from act import db
while True:
    with db.open_db() as c:
        r = c.execute("SELECT status, result FROM jobs WHERE account_id = ? AND action = ?"
                      " ORDER BY created_at DESC LIMIT 1", (int(sys.argv[1]), sys.argv[2])).fetchone()
    if r and r["status"] in ("succeeded", "failed"):
        print(f"    -> {sys.argv[2]}: job {r['status']}, provider status '{r['result']}'"); break
    time.sleep(1)
PY
}

echo "Preparing (clean start, servers, runner, one existing member)..."
bash scripts/stop.sh > /dev/null
rm -rf data
bash scripts/start.sh > /dev/null
source scripts/env.sh
python -m act.runner > data/logs/runner.log 2>&1 &
echo $! >> data/pids
switch '{"captcha_signup": false, "captcha_login": false}'
python -m act.cli new-account "Arun" streamly > /dev/null      # account 1: active before the demo
python -m act.cli activate 1 > /dev/null
wait_for 1 activate
switch '{"captcha_signup": true, "captcha_login": true}'         # the guards go on duty
echo "Ready. Dashboard: http://127.0.0.1:8000/   Hand-offs: http://127.0.0.1:8000/handoffs"

step "1. New member Priya picks Tunebox and Streamly" \
     "Tunebox has a partner API, so no browser at all. Streamly is browser-only, and it has a CAPTCHA at signup."
python -m act.cli new-account "Priya" tunebox                  # account 2
python -m act.cli add-account 2 streamly                       # account 3
python -m act.cli activate 2
python -m act.cli activate 3
wait_for 2 activate

step "2. The Streamly job hit the CAPTCHA and paused" \
     "The robot never touches the CAPTCHA. It keeps the browser open and puts a hand-off in the queue. Open the hand-off queue and solve it in the live view."
wait_for 3 activate

step "3. Cancel Priya's Streamly: the login CAPTCHA is ON" \
     "The robot saved its login after activation, so it goes straight to the account page: no login, no CAPTCHA."
python -m act.cli cancel 3
wait_for 3 cancel

step "4. For comparison: cancel Arun with a FRESH browser" \
     "Same provider, same guard, but no saved session: it has to log in and hits the wall. Solve it in the live view."
python -m act.cli cancel 1 --fresh-session
wait_for 1 cancel

step "5. The dashboard" \
     "CAPTCHA rate: cancel with a new session 100%, reused session 0%, partner API 0%. Plus hand-off time and success per provider."
echo "Open http://127.0.0.1:8000/  -  stop everything later with: bash scripts/stop.sh"
