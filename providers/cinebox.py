"""Cinebox: fake film service. Browser only (no partner API).
Run: uvicorn providers.cinebox:app --port 8003
"""
from providers.app import create_app
from providers.config import ProviderConfig

app = create_app(ProviderConfig(
    key="cinebox",
    display_name="Cinebox",
    color="#a3202f",
    plans={"standard": "Standard - $9.99/mo", "family": "Family - $15.99/mo"},
))
