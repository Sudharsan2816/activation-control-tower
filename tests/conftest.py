"""Every test starts with no model key, even if dev.env was loaded in this shell: tests never call a paid API."""
import pytest


@pytest.fixture(autouse=True)
def no_model_keys(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
