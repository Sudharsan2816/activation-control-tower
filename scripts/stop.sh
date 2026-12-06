#!/usr/bin/env bash
# Stops this project's servers: the ones start.sh launched AND any started by hand.
cd "$(dirname "$0")/.."
[ -f data/pids ] && kill $(cat data/pids) 2>/dev/null; rm -f data/pids
pkill -f "uvicorn (act\.server|providers\.(streamly|tunebox)):app" 2>/dev/null
pkill -f "python -m act.runner" 2>/dev/null
sleep 1
if command -v ss >/dev/null && ss -ltn | grep -qE ':800[0-2] '; then
  echo "WARNING: something is still using port 8000/8001/8002:"; ss -ltnp | grep -E ':800[0-2] '
else
  echo "stopped (ports 8000-8002 are free)"
fi
