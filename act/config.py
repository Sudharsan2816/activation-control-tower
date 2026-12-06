"""Per-provider settings and data folders. Adding a provider = adding an entry here."""
import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("ACT_DATA_DIR", "data"))
SCREENSHOT_DIR = DATA_DIR / "screenshots"
SESSION_DIR = DATA_DIR / "sessions"

PROVIDERS = {
    "streamly": {
        "adapter": "browser",              # browser automation (no partner API)
        "base_url": os.environ.get("STREAMLY_URL", "http://127.0.0.1:8001"),
        "plan_label": "Basic with ads - $7.99/mo",
        "max_concurrent": 1,               # at most 1 browser on this provider at a time
    },
    "tunebox": {
        "adapter": "api",                  # has a partner API: no browser, no CAPTCHA
        "base_url": os.environ.get("TUNEBOX_URL", "http://127.0.0.1:8002"),
        "plan_label": "Individual - $10.99/mo",
        "api_plan": "individual",
        "max_concurrent": 2,
    },
}
