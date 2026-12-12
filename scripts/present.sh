#!/usr/bin/env bash
# Run the whole product locally:  bash scripts/present.sh          (robot's browser hidden)
#                                    bash scripts/present.sh --watch  (see the robot click, slowed down)
#                                    bash scripts/present.sh stop
# Every start is a clean start. It has its own data folder (demo-data/) and ports (8100-8104),
# so it never touches data/ or the servers from start.sh.
set -euo pipefail
cd "$(dirname "$0")/.."
export ACT_DATA_DIR=demo-data

stop() {
  [ -f demo-data/pids ] || return 0
  while read -r pid; do  # only OUR processes: a reused pid with another command is left alone
    if ps -p "$pid" -o args= 2>/dev/null | grep -qE "act\.|providers\."; then kill "$pid" 2>/dev/null || true; fi
  done < demo-data/pids
  rm -f demo-data/pids
  sleep 1
}

stop
if [ "${1:-}" = stop ]; then echo "demo stopped"; exit 0; fi
[ -f dev.env ] && [ -d .venv ] || { echo "run first: bash scripts/setup.sh"; exit 1; }
source scripts/env.sh
export ACT_HEADLESS=1
export CONTROL_TOWER_URL=http://127.0.0.1:8100
export STREAMLY_URL=http://127.0.0.1:8101 TUNEBOX_URL=http://127.0.0.1:8102 CINEBOX_URL=http://127.0.0.1:8103 DAILYREAD_URL=http://127.0.0.1:8104
export ACT_CHECK_EVERY_S=${ACT_CHECK_EVERY_S:-20}   # every account each 20 s here; once a day by default
export ACT_AUTO_CANCEL_NOTICE_S=${ACT_AUTO_CANCEL_NOTICE_S:-60}   # notice before an automatic cancel: 60 s here, 7 days by default
# A dev.env from before these two providers existed has no secret for them. The data is new each start, so make one.
export WEBHOOK_SECRET_CINEBOX=${WEBHOOK_SECRET_CINEBOX:-$(python -c "import secrets; print(secrets.token_hex(32))")}
export WEBHOOK_SECRET_DAILYREAD=${WEBHOOK_SECRET_DAILYREAD:-$(python -c "import secrets; print(secrets.token_hex(32))")}
export CONTROL_TOWER_WEBHOOK_URL=$CONTROL_TOWER_URL/webhooks/email
if ss -ltn | grep -qE ':810[0-4] '; then echo "ports 8100-8104 are in use by something else"; exit 1; fi

rm -rf demo-data && mkdir -p demo-data/logs
run() { local name=$1; shift; "$@" > "demo-data/logs/$name.log" 2>&1 & echo $! >> demo-data/pids; }
run control_tower uvicorn act.server:app --port 8100
run streamly uvicorn providers.streamly:app --port 8101
run tunebox uvicorn providers.tunebox:app --port 8102
run cinebox uvicorn providers.cinebox:app --port 8103
run dailyread uvicorn providers.dailyread:app --port 8104
for url in "$CONTROL_TOWER_URL/" "$STREAMLY_URL/" "$TUNEBOX_URL/" "$CINEBOX_URL/" "$DAILYREAD_URL/"; do
  curl -sf --retry 30 --retry-delay 1 --retry-connrefused -o /dev/null "$url" || { echo "$url did not start; see demo-data/logs/"; exit 1; }
done
run runner python -m act.runner
echo "Setting up three existing members with the real robot (about 10 s)..."
python -m act.seed
if [ "${1:-}" = --watch ]; then  # the members above are set up fast and hidden; from here on you see the robot
  kill "$(tail -1 demo-data/pids)"; sed -i '$d' demo-data/pids
  export ACT_HEADLESS=0 ACT_SLOW_MO_MS=350 ACT_CHECK_EVERY_S=120   # fewer windows popping up for routine checks
  run runner_watch python -m act.runner
fi
if [ -n "${ANTHROPIC_API_KEY:-}" ]; then echo "AI decisions by: ${ACT_HEAL_MODEL:-claude-opus-5-5}"
elif [ -n "${GROQ_API_KEY:-}" ]; then echo "AI decisions by: Groq, ${GROQ_MODEL:-openai/gpt-oss-20b}"
else echo "AI decisions by: the offline rules (no ANTHROPIC_API_KEY or GROQ_API_KEY in dev.env)"; fi
echo "Member side:  $CONTROL_TOWER_URL/"
echo "Operations:   $CONTROL_TOWER_URL/ops"
echo "Sandbox:      $CONTROL_TOWER_URL/sandbox"
echo "Stop with:    bash scripts/present.sh stop"
