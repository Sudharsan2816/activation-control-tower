"""The one place that talks to a language model. Callers give a system prompt, the user text and a
pydantic schema, and get back an instance of that schema, or None.

Which model: Claude if ANTHROPIC_API_KEY is set, else Groq if GROQ_API_KEY is set, else none.
With none, available() is False and the callers use their offline fallback (rules, word matcher).
So the product works with no key at all, and switching provider is an environment change, not a code change.

Every failure (network, timeout, rate limit, output that doesn't fit the schema) becomes LLMError,
so a caller needs one except clause and then falls back.
"""
import os
from typing import TypeVar

import anthropic
import httpx
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"  # Groq's OpenAI-compatible endpoint
# gpt-oss-20b: a Groq production model with strict JSON-schema output, and fast. 120b is the bigger option.
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")


class LLMError(Exception):
    """The model could not give a usable answer. The caller falls back; it never crashes."""


def provider() -> str | None:
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "claude"
    if os.environ.get("GROQ_API_KEY"):
        return "groq"
    return None


def available() -> bool:
    return provider() is not None


def parse(system: str, user: str, schema: type[T], claude_model: str, timeout: float) -> tuple[T | None, str]:
    """Returns (answer or None, the model's name). None means the model answered but gave nothing usable."""
    if provider() == "claude":
        return _claude(system, user, schema, claude_model, timeout), claude_model
    if provider() == "groq":
        return _groq(system, user, schema, timeout), GROQ_MODEL
    raise LLMError("no model configured")


def _claude(system: str, user: str, schema: type[T], model: str, timeout: float) -> T | None:
    client = anthropic.Anthropic(timeout=timeout, max_retries=0)
    try:
        resp = client.messages.parse(model=model, max_tokens=4000, system=system, output_config={"effort": "low"},
                                     messages=[{"role": "user", "content": user}], output_format=schema)
    except (anthropic.APIError, ValueError) as exc:
        raise LLMError(type(exc).__name__) from exc
    return resp.parsed_output


def _groq(system: str, user: str, schema: type[T], timeout: float) -> T | None:
    # strict json_schema: Groq constrains the output to the schema. pydantic builds the schema from the same
    # class we validate with, so the two can't drift apart.
    body = {
        "model": GROQ_MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": schema.__name__, "strict": True,
                                            "schema": schema.model_json_schema()}},
        "temperature": 0,  # a label or a button name: we want the same answer every time
    }
    try:
        resp = httpx.post(GROQ_URL, json=body, timeout=timeout,
                          headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"})
        resp.raise_for_status()  # 401 bad key, 429 rate limit, 5xx: all become LLMError below
        content = resp.json()["choices"][0]["message"].get("content")
        # Validate again here anyway: we don't trust the provider to enforce our schema for us.
        return schema.model_validate_json(content) if content else None
    except (httpx.HTTPError, KeyError, IndexError, ValidationError, ValueError) as exc:
        raise LLMError(type(exc).__name__) from exc
