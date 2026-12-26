from unittest.mock import Mock

import requests

import key_check
from adzuna_search import AdzunaError
from credentials import Credentials


def test_only_supplied_providers_are_checked(monkeypatch):
    monkeypatch.setattr(key_check, "search_jobs", lambda *a, **kw: [])
    assert key_check.check_keys(Credentials(adzuna_app_id="i", adzuna_app_key="k")) == {
        "adzuna": {"ok": True, "message": "Keys accepted."}
    }


def test_rejected_and_half_entered_adzuna_keys(monkeypatch):
    monkeypatch.setattr(key_check, "search_jobs", Mock(side_effect=AdzunaError("Adzuna rejected the request (401).")))
    assert not key_check.check_keys(Credentials(adzuna_app_id="i", adzuna_app_key="k"))["adzuna"]["ok"]
    assert "both" in key_check.check_keys(Credentials(adzuna_app_id="i"))["adzuna"]["message"]


def test_serpapi_reports_searches_left_and_hides_the_key_on_failure(monkeypatch):
    ok = Mock(ok=True, status_code=200, json=lambda: {"total_searches_left": 42})
    monkeypatch.setattr(key_check.requests, "get", lambda *a, **kw: ok)
    assert "42" in key_check.check_keys(Credentials(serpapi_key="s"))["serpapi"]["message"]

    monkeypatch.setattr(key_check.requests, "get", Mock(side_effect=requests.ConnectionError("api_key=secret")))
    assert "secret" not in key_check.check_keys(Credentials(serpapi_key="secret"))["serpapi"]["message"]
