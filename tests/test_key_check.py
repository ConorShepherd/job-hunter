from unittest.mock import Mock

import requests

import key_check
from credentials import Credentials


def test_only_supplied_providers_are_checked():
    assert key_check.check_keys(Credentials()) == {}


def test_openai_and_google_keys_are_checked_by_looking_up_the_model(monkeypatch):
    urls = []

    def send(provider, key, method, url, timeout):
        urls.append((method, url))
        return (200, {}) if provider == "openai" else (401, {})

    monkeypatch.setattr(key_check, "send", send)
    checks = key_check.check_keys(Credentials(openai_key="o", google_key="g"))

    assert checks["openai"] == {"ok": True, "message": "Key accepted."}
    assert checks["google"] == {"ok": False, "message": "Google did not accept this key."}
    assert urls == [
        ("GET", "https://api.openai.com/v1/models/gpt-6-luna"),
        ("GET", "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite"),
    ]


def test_serpapi_reports_searches_left_and_hides_the_key_on_failure(monkeypatch):
    ok = Mock(ok=True, status_code=200, json=lambda: {"total_searches_left": 42})
    monkeypatch.setattr(key_check.requests, "get", lambda *a, **kw: ok)
    assert "42" in key_check.check_keys(Credentials(serpapi_key="s"))["serpapi"]["message"]

    monkeypatch.setattr(key_check.requests, "get", Mock(side_effect=requests.ConnectionError("api_key=secret")))
    assert "secret" not in key_check.check_keys(Credentials(serpapi_key="secret"))["serpapi"]["message"]
