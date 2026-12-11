"""Remove emails and long numbers from free text before it is stored or leaves this system."""
import re


def redact(text: str) -> str:
    return re.sub(r"\d(?:[ -]?\d){3,}", "[number]", re.sub(r"\S+@\S+", "[email]", text))
