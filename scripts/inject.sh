#!/usr/bin/env bash
# Inject a fault into the running demo (started with scripts/present.sh), then watch the robot detect it:
#   bash scripts/inject.sh payment | decline | captcha | rename | unused | all | clean
#   bash scripts/inject.sh payment --provider cinebox      bash scripts/inject.sh all --no-follow
# See act/inject.py for what each fault does.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f demo-data/pids ] || { echo "the demo is not running: start it with bash scripts/present.sh"; exit 1; }
source scripts/env.sh
[ -f demo-data/pace.env ] && { set -a; source demo-data/pace.env; set +a; }
export ACT_DATA_DIR=demo-data CONTROL_TOWER_URL=http://127.0.0.1:8100
exec python -m act.inject "$@"
