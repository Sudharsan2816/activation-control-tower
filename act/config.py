"""Per-provider settings and data folders. Adding a provider = adding an entry here."""
import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("ACT_DATA_DIR", "data"))
SCREENSHOT_DIR = DATA_DIR / "screenshots"
SESSION_DIR = DATA_DIR / "sessions"
CONTROL_TOWER_URL = os.environ.get("CONTROL_TOWER_URL", "http://127.0.0.1:8000")
WORKERS = int(os.environ.get("ACT_WORKERS", "4"))                 # jobs running at the same time
CHECK_EVERY_S = int(os.environ.get("ACT_CHECK_EVERY_S", "86400"))  # how often each live account is checked
AUTO_CANCEL_NOTICE_S = int(os.environ.get("ACT_AUTO_CANCEL_NOTICE_S", str(7 * 86400)))  # notice before an automatic cancel

# adapter:        browser = drive the website (no partner API), api = partner API, so no browser and no CAPTCHA
# max_concurrent: a job waiting for a person holds a slot, so 1 would let one CAPTCHA block everyone
PROVIDERS = {
    "streamly": {
        "name": "Streamly", "what": "Series and shows", "color": "#5b3fd4", "price": 7.99,
        "adapter": "browser", "max_concurrent": 3,
        "base_url": os.environ.get("STREAMLY_URL", "http://127.0.0.1:8001"),
        "plan_label": "Basic with ads - $7.99/mo",
    },
    "tunebox": {
        "name": "Tunebox", "what": "Music", "color": "#b85c00", "price": 10.99,
        "adapter": "api", "max_concurrent": 2,
        "base_url": os.environ.get("TUNEBOX_URL", "http://127.0.0.1:8002"),
        "plan_label": "Individual - $10.99/mo", "api_plan": "individual",
    },
    "cinebox": {
        "name": "Cinebox", "what": "Films", "color": "#a3202f", "price": 9.99,
        "adapter": "browser", "max_concurrent": 3,
        "base_url": os.environ.get("CINEBOX_URL", "http://127.0.0.1:8003"),
        "plan_label": "Standard - $9.99/mo",
    },
    "dailyread": {
        "name": "Dailyread", "what": "News", "color": "#1f4e79", "price": 6.99,
        "adapter": "browser", "max_concurrent": 3,
        "base_url": os.environ.get("DAILYREAD_URL", "http://127.0.0.1:8004"),
        "plan_label": "Digital - $6.99/mo",
    },
}
