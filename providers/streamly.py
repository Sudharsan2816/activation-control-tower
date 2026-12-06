"""Streamly: fake video service. Browser only (no partner API).
Run: uvicorn providers.streamly:app --port 8001
"""
from providers.app import create_app
from providers.config import ProviderConfig

app = create_app(ProviderConfig(
    key="streamly",
    display_name="Streamly",
    color="#5b3fd4",
    plans={"basic_ads": "Basic with ads - $7.99/mo", "premium": "Premium, no ads - $17.99/mo"},
))
