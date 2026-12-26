"""Check each supplied API key with the cheapest call its provider offers."""
from __future__ import annotations

from dataclasses import asdict, dataclass

import anthropic
import requests

from ai_client import GOOGLE_URL, MODELS, OPENAI_URL, describe_failure, send
from credentials import Credentials

SERPAPI_ACCOUNT_URL = "https://serpapi.com/account.json"  # free: does not count towards the quota


@dataclass
class KeyStatus:
    ok: bool
    message: str


def check_keys(credentials: Credentials) -> dict[str, dict]:
    """Return a status for each provider that has keys; providers left blank are omitted."""
    checks = {}
    if credentials.anthropic_key:
        checks["anthropic"] = _check_anthropic(credentials.anthropic_key)
    if credentials.openai_key:
        checks["openai"] = _check_model("openai", credentials.openai_key, OPENAI_URL)
    if credentials.google_key:
        checks["google"] = _check_model("google", credentials.google_key, GOOGLE_URL)
    if credentials.serpapi_key:
        checks["serpapi"] = _check_serpapi(credentials.serpapi_key)
    return {name: asdict(status) for name, status in checks.items()}


def _check_anthropic(api_key: str) -> KeyStatus:
    try:
        anthropic.Anthropic(api_key=api_key, timeout=15.0, max_retries=0).models.list(limit=1)
    except anthropic.AuthenticationError:
        return KeyStatus(False, "Anthropic did not accept this key.")
    except anthropic.APIStatusError as exc:
        return KeyStatus(False, f"Anthropic returned an error ({exc.status_code}).")
    except anthropic.APIConnectionError:
        return KeyStatus(False, "Could not reach Anthropic. Try again shortly.")
    except (UnicodeEncodeError, ValueError):
        return KeyStatus(False, "This does not look like an Anthropic key.")
    return KeyStatus(True, "Key accepted.")


def _check_model(provider: str, api_key: str, base_url: str) -> KeyStatus:
    """Look up the model that searches use. This is free, so it can't tell whether the account has credit."""
    status, data = send(provider, api_key, "GET", f"{base_url}/models/{MODELS[provider]}", timeout=15)
    if status == 200:
        return KeyStatus(True, "Key accepted.")
    return KeyStatus(False, describe_failure(provider, api_key, status, data))


def _check_serpapi(api_key: str) -> KeyStatus:
    try:
        response = requests.get(SERPAPI_ACCOUNT_URL, params={"api_key": api_key}, timeout=15)
        data = response.json() if response.ok else {}
    except (requests.RequestException, ValueError):
        return KeyStatus(False, "Could not reach SerpApi. Try again shortly.")
    if response.status_code == 401:
        return KeyStatus(False, "SerpApi did not accept this key.")
    if not response.ok:
        return KeyStatus(False, f"SerpApi returned an error ({response.status_code}).")
    left = data.get("total_searches_left")
    return KeyStatus(True, "Key accepted." if left is None else f"Key accepted. {left} searches left.")
