"""Ask whichever AI provider a key belongs to for one structured answer.

Anthropic goes through its SDK. OpenAI and Google are one plain HTTPS request each, so they need no SDK of their own.
"""
from __future__ import annotations

import json
import time
from typing import Optional

import anthropic
import requests

from credentials import AIAccount, redact

MODELS = {
    "anthropic": "claude-haiku-4-5-20251001",
    "openai": "gpt-6-luna",
    "google": "gemini-3.5-flash-lite",
}
PROVIDER_NAMES = {"anthropic": "Anthropic", "openai": "OpenAI", "google": "Google"}
OPENAI_URL = "https://api.openai.com/v1"
GOOGLE_URL = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT_SECONDS = 180
RETRY_WAITS = (5, 20)  # seconds; a Google or OpenAI per-minute limit often clears in this time
# OpenAI and Google count the model's hidden reasoning towards the output limit, so leave room for it.
REASONING_TOKENS = 8192


class AIError(RuntimeError):
    """Its message is safe to show to the person whose key it is."""


def ask(account: AIAccount, prompt: str, tool: dict, max_tokens: int) -> dict:
    """Return the model's answer to `prompt`, as an object matching the tool's input schema."""
    return _ASK[account.provider](account.key, prompt, tool, max_tokens)


def _ask_anthropic(key: str, prompt: str, tool: dict, max_tokens: int) -> dict:
    try:
        response = anthropic.Anthropic(api_key=key).messages.create(
            model=MODELS["anthropic"],
            max_tokens=max_tokens,
            tools=[tool],
            tool_choice={"type": "tool", "name": tool["name"]},
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.APIError as exc:
        raise AIError(f"Claude API error: {exc}") from exc
    answer = next((block.input for block in response.content if block.type == "tool_use"), None)
    return answer if isinstance(answer, dict) else {}


def _ask_openai(key: str, prompt: str, tool: dict, max_tokens: int) -> dict:
    data = _post("openai", key, f"{OPENAI_URL}/responses", {
        "model": MODELS["openai"],
        "input": prompt,
        "store": False,  # otherwise OpenAI keeps the CV for at least 30 days
        "reasoning": {"effort": "low"},
        "max_output_tokens": max_tokens + REASONING_TOKENS,
        "text": {"format": {
            "type": "json_schema", "name": tool["name"], "strict": True, "schema": strict_schema(tool["input_schema"]),
        }},
    })
    try:
        # This model sometimes adds a "commentary" message, which can be notes or a second copy of the answer.
        messages = [item for item in data["output"] if item["type"] == "message" and item.get("phase") != "commentary"]
        text = "".join(part["text"] for part in messages[-1]["content"] if part["type"] == "output_text")
    except (KeyError, IndexError, TypeError):
        text = ""
    return _parse("openai", text)


def _ask_google(key: str, prompt: str, tool: dict, max_tokens: int) -> dict:
    data = _post("google", key, f"{GOOGLE_URL}/models/{MODELS['google']}:generateContent", {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "maxOutputTokens": max_tokens + REASONING_TOKENS,
            "responseFormat": {
                "text": {"mimeType": "APPLICATION_JSON", "schema": strict_schema(tool["input_schema"])},
            },
        },
    })
    try:
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
    except (KeyError, IndexError, TypeError, AttributeError):
        text = ""
    return _parse("google", text)


_ASK = {"anthropic": _ask_anthropic, "openai": _ask_openai, "google": _ask_google}


def strict_schema(schema: dict) -> dict:
    """OpenAI's strict mode needs every property to be required, so optional ones may be null instead."""
    schema = dict(schema)
    if schema["type"] == "array":
        schema["items"] = strict_schema(schema["items"])
    elif schema["type"] == "object":
        required = schema.get("required", [])
        properties = {name: strict_schema(value) for name, value in schema["properties"].items()}
        for name, value in properties.items():
            if name not in required:
                value["type"] = [value["type"], "null"]
                value["description"] = f"{value.get('description', '')} Use null to omit it.".strip()
        schema.update(properties=properties, required=list(properties), additionalProperties=False)
    return schema


def _parse(provider: str, text: str) -> dict:
    try:
        answer = json.loads(text)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise AIError(f"{PROVIDER_NAMES[provider]} did not return a complete answer. Please try again.")
    return answer


def _post(provider: str, key: str, url: str, body: dict) -> dict:
    for wait in (*RETRY_WAITS, None):
        status, data = send(provider, key, "POST", url, body)
        if status == 200:
            return data
        temporary = status is not None and (status >= 500 or (status == 429 and not _out_of_credit(data)))
        if wait is None or not temporary:
            break
        time.sleep(wait)
    raise AIError(describe_failure(provider, key, status, data))


def send(
    provider: str, key: str, method: str, url: str, body: Optional[dict] = None, timeout: float = TIMEOUT_SECONDS
) -> tuple[Optional[int], dict]:
    """Return the HTTP status and JSON reply from OpenAI or Google. The status is None if there was no reply."""
    # The key goes in a header, never the URL, so it can't end up in an error message or a proxy's log.
    headers = {"Authorization": f"Bearer {key}"} if provider == "openai" else {"x-goog-api-key": key}
    try:
        response = requests.request(
            method, url, headers=headers, json=body, timeout=timeout,
            allow_redirects=False,  # a redirect must not carry the key to another site
        )
    except (requests.exceptions.InvalidHeader, UnicodeEncodeError):
        return 401, {}  # characters that no real key has
    except requests.RequestException:
        return None, {}
    try:
        data = response.json()
    except ValueError:
        data = {}
    return response.status_code, data if isinstance(data, dict) else {}


def _error(data: dict) -> dict:
    error = data.get("error")
    return error if isinstance(error, dict) else {}


def _out_of_credit(data: dict) -> bool:
    return "insufficient_quota" in (_error(data).get("code"), _error(data).get("type"))


def describe_failure(provider: str, key: str, status: Optional[int], data: dict) -> str:
    name = PROVIDER_NAMES[provider]
    # Google answers 400, not 401, for some keys it does not know.
    if status == 401 or "API_KEY_INVALID" in json.dumps(_error(data)):
        return f"{name} did not accept this key."
    if status is None:
        return f"Could not reach {name}. Try again shortly."
    if _out_of_credit(data):
        return "This OpenAI account has no credit left. Add some in its billing settings, then try again."
    detail = redact(str(_error(data).get("message") or ""), key)[:200]
    if status == 429:
        return f"This key has reached its {name} usage limit. Wait a while, then try again. {detail}".strip()
    return f"{name} returned an error ({status}). {detail}".strip()
