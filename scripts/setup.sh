#!/usr/bin/env bash
# One-time setup: virtualenv, packages, browser, and dev.env with fresh random secrets.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt
playwright install chromium
[ -f dev.env ] && mv dev.env dev.env.bak && echo "old dev.env saved as dev.env.bak"
cat > dev.env <<ENV
WEBHOOK_SECRET_STREAMLY=$(python -c "import secrets; print(secrets.token_hex(32))")
WEBHOOK_SECRET_TUNEBOX=$(python -c "import secrets; print(secrets.token_hex(32))")
WEBHOOK_SECRET_CINEBOX=$(python -c "import secrets; print(secrets.token_hex(32))")
WEBHOOK_SECRET_DAILYREAD=$(python -c "import secrets; print(secrets.token_hex(32))")
PARTNER_API_KEY_TUNEBOX=$(python -c "import secrets; print(secrets.token_hex(32))")
CONTROL_TOWER_WEBHOOK_URL=http://127.0.0.1:8000/webhooks/email
VAULT_KEY=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
ACT_HEADLESS=0
ENV
rm -rf data   # new vault key = old encrypted data can't be read, so start clean
echo "setup done"
