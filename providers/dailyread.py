"""Dailyread: fake news service. Browser only (no partner API).
Run: uvicorn providers.dailyread:app --port 8004
"""
from providers.app import create_app
from providers.config import ProviderConfig

app = create_app(ProviderConfig(
    key="dailyread",
    display_name="Dailyread",
    color="#1f4e79",
    plans={"digital": "Digital - $6.99/mo", "all_access": "All access - $12.99/mo"},
))
