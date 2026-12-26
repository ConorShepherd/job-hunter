"""Check each supplied API key with the cheapest call its provider offers."""
from __future__ import annotations

from dataclasses import asdict, dataclass

import anthropic
import requests

from adzuna_search import AdzunaError, search_jobs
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
    if credentials.has_adzuna:
        checks["adzuna"] = _check_adzuna(credentials)
    elif credentials.adzuna_app_id or credentials.adzuna_app_key:
        checks["adzuna"] = KeyStatus(False, "Adzuna needs both the app ID and the app key.")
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


def _check_adzuna(credentials: Credentials) -> KeyStatus:
    try:
        search_jobs(
            credentials.adzuna_app_id, credentials.adzuna_app_key, "engineer",
            country="gb", max_results=1, results_per_page=1,
        )
    except AdzunaError as exc:
        return KeyStatus(False, "Adzuna did not accept these keys." if "401" in str(exc) else str(exc))
    return KeyStatus(True, "Keys accepted.")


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
