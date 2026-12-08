#!/usr/bin/env bash
# Starts the control tower UI (8000), the four providers (8001-8004) and the robot (runner) in the background.
set -euo pipefail
cd "$(dirname "$0")/.."
source .venv/bin/activate
set -a; source dev.env; set +a
mkdir -p data/logs
uvicorn act.server:app --port 8000        > data/logs/control_tower.log 2>&1 & echo $! >  data/pids
uvicorn providers.streamly:app --port 8001 > data/logs/streamly.log     2>&1 & echo $! >> data/pids
uvicorn providers.tunebox:app  --port 8002 > data/logs/tunebox.log      2>&1 & echo $! >> data/pids
uvicorn providers.cinebox:app  --port 8003 > data/logs/cinebox.log      2>&1 & echo $! >> data/pids
uvicorn providers.dailyread:app --port 8004 > data/logs/dailyread.log   2>&1 & echo $! >> data/pids
sleep 2
python -m act.runner                       > data/logs/runner.log       2>&1 & echo $! >> data/pids
echo "running: member site    http://127.0.0.1:8000/"
echo "         operations     http://127.0.0.1:8000/ops"
echo "         robot log      tail -f data/logs/runner.log"
echo "         Streamly      http://127.0.0.1:8001/admin"
echo "         Tunebox       http://127.0.0.1:8002/admin"
echo "logs in data/logs/   stop with: ./scripts/stop.sh"
