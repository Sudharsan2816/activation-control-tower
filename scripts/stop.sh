#!/usr/bin/env bash
# Stops this project's servers: the ones start.sh launched AND any started by hand.
cd "$(dirname "$0")/.."
[ -f data/pids ] && kill $(cat data/pids) 2>/dev/null; rm -f data/pids
pkill -f "uvicorn (act\.server|providers\.(streamly|tunebox|cinebox|dailyread)):app" 2>/dev/null
pkill -f "python -m act.runner" 2>/dev/null
sleep 1
if command -v ss >/dev/null && ss -ltn | grep -qE ':800[0-4] '; then
  echo "WARNING: something is still using port 8000-8004:"; ss -ltnp | grep -E ':800[0-4] '
else
  echo "stopped (ports 8000-8004 are free)"
fi
