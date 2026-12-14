#!/usr/bin/env bash
# Measure the whole product and write the numbers into README.md (the "Results" section).
#   bash scripts/measure.sh
# It starts a CLEAN demo (anything in demo-data/ is lost), runs every demo scenario, then stops the demo.
# About 3 minutes. Run `bash scripts/present.sh` afterwards for a fresh demo.
set -euo pipefail
cd "$(dirname "$0")/.."
export ACT_CHECK_EVERY_S=30          # each live account checked every 30 s (27 accounts, 4 workers)
export ACT_AUTO_CANCEL_NOTICE_S=15   # a short notice so the run doesn't take minutes
export ACT_HANDOFF_TIMEOUT_S=15      # nobody solves the CAPTCHA here, so its hand-off expires after 15 s
bash scripts/present.sh
source scripts/env.sh
export ACT_DATA_DIR=demo-data CONTROL_TOWER_URL=http://127.0.0.1:8100
python -m evals.measure
bash scripts/present.sh stop
