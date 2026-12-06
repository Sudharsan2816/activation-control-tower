"""Tunebox: fake music service. Has the website AND a partner API.
Run: uvicorn providers.tunebox:app --port 8002
"""
from providers.app import create_app
from providers.config import ProviderConfig

app = create_app(ProviderConfig(
    key="tunebox",
    display_name="Tunebox",
    color="#d9730d",
    plans={"individual": "Individual - $10.99/mo", "duo": "Duo - $14.99/mo"},
    partner_api=True,
))
