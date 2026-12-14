#!/usr/bin/env bash
# Stops this project's servers on ports 8000-8004: the ones start.sh launched AND any started by hand.
# The present.sh demo (ports 8100-8104, demo-data/) is left running; stop it with: bash scripts/present.sh stop
cd "$(dirname "$0")/.."
[ -f data/pids ] && kill $(cat data/pids) 2>/dev/null; rm -f data/pids
pkill -f "uvicorn (act\.server|providers\.(streamly|tunebox|cinebox|dailyread)):app --port 800[0-4]" 2>/dev/null
for pid in $(pgrep -f "python -m act.runner"); do   # a runner has no port, so skip the demo's by its pid file
  grep -qx "$pid" demo-data/pids 2>/dev/null || kill "$pid" 2>/dev/null
done
sleep 1
if command -v ss >/dev/null && ss -ltn | grep -qE ':800[0-4] '; then
  echo "WARNING: something is still using port 8000-8004:"; ss -ltnp | grep -E ':800[0-4] '
else
  echo "stopped (ports 8000-8004 are free)"
fi
