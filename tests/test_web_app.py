import io
import json
import threading

import pytest
from pypdf import PdfWriter
from starlette.testclient import TestClient

import web_app
from adzuna_search import JobListing
from cv_extraction import JobCriteria
from cv_parser import CVParseError, extract_text_isolated
from job_scoring import ScoredJob
from pipeline import SearchFailedError, SearchResult
from web_limits import RateLimiter

KEYS = {"anthropic_key": "ann-anthropic", "adzuna_app_id": "ann-id", "adzuna_app_key": "ann-adzuna"}
PDF = b"%PDF-1.4 fake"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(web_app, "search_limiter", RateLimiter(100, 60))
    monkeypatch.setattr(web_app, "key_check_limiter", RateLimiter(100, 60))
    monkeypatch.setattr(web_app, "extract_text_isolated", lambda data: "cv text")
    return TestClient(web_app.app)


def _search(client, data=KEYS, cv=PDF):
    return client.post("/api/search", data=data, files={"cv": ("cv.pdf", cv, "application/pdf")})


def _events(response):
    return [json.loads(line) for line in response.text.splitlines()]


def _result():
    job = JobListing("Engineer", "Acme", "London", 1, 2, "2026-01-01", "https://x.test", "long text", "1", "adzuna")
    return SearchResult(JobCriteria(["Engineer"], None, None, None), [job], [ScoredJob(job, 90, "fits")], country="gb")


def test_search_uses_the_visitors_keys_and_preferences(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "host-key")
    monkeypatch.setenv("SERPAPI_API_KEY", "host-key")
    seen = {}

    def run_search(cv_text, credentials, options, profile, progress, use_cache=False):
        seen.update(credentials=credentials, options=options, profile=profile, use_cache=use_cache)
        progress("working")
        return _result()

    monkeypatch.setattr(web_app, "run_search", run_search)
    response = _search(client, {**KEYS, "country": "gb", "distance": "40", "excluded_companies": "Foo, Bar"})
    events = _events(response)

    assert seen["credentials"].anthropic_key == "ann-anthropic"
    assert seen["credentials"].serpapi_key is None
    assert seen["options"].country == "gb"
    assert seen["profile"].max_commute_miles == 40
    assert seen["profile"].excluded_companies == ["Foo", "Bar"]
    assert seen["use_cache"] is False
    assert events[-1]["type"] == "result"
    assert events[-1]["jobs"][0]["score"] == 90
    assert "ann-" not in response.text


@pytest.mark.parametrize(
    "data, cv, message",
    [
        ({"anthropic_key": "a"}, PDF, "job board"),
        ({**KEYS, "country": "../"}, PDF, "too long"),
        ({**KEYS, "country": "G1"}, PDF, "two-letter"),
        ({**KEYS, "distance": "far"}, PDF, "whole number"),
        ({**KEYS, "max_results_per_title": "9999"}, PDF, "between"),
        (KEYS, b"<html>", "not a PDF"),
    ],
)
def test_search_rejects_bad_input_before_spending_anything(client, monkeypatch, data, cv, message):
    monkeypatch.setattr(web_app, "run_search", lambda *a, **kw: pytest.fail("should not search"))
    response = _search(client, data, cv)
    assert response.status_code == 400
    assert message in response.json()["error"]


def test_oversized_uploads_are_refused(client):
    response = _search(client, cv=PDF + b"x" * web_app.MAX_BODY_BYTES)
    assert response.status_code == 413
    assert "content-security-policy" in response.headers


def test_expected_errors_are_shown_and_unexpected_ones_are_hidden(client, monkeypatch, caplog):
    def fail(error):
        def run_search(*args, **kwargs):
            raise error
        return run_search

    monkeypatch.setattr(web_app, "run_search", fail(SearchFailedError("every search failed")))
    assert _events(_search(client))[-1] == {"type": "error", "message": "every search failed"}

    monkeypatch.setattr(web_app, "run_search", fail(ValueError("ann-anthropic and CV text")))
    last = _events(_search(client))[-1]
    assert last["type"] == "error"
    assert "ann-anthropic" not in last["message"]
    assert "ValueError" in caplog.text
    assert "ann-anthropic" not in caplog.text


def test_search_slots_limit_concurrency_and_are_released(client, monkeypatch):
    monkeypatch.setattr(web_app, "search_slots", threading.BoundedSemaphore(1))
    monkeypatch.setattr(web_app, "run_search", lambda *a, **kw: _result())
    assert _search(client).status_code == 200
    assert _search(client).status_code == 200
    web_app.search_slots.acquire()
    assert _search(client).status_code == 503


def test_searches_and_key_checks_are_rate_limited(client, monkeypatch):
    monkeypatch.setattr(web_app, "run_search", lambda *a, **kw: _result())
    monkeypatch.setattr(web_app, "search_limiter", RateLimiter(1, 60))
    monkeypatch.setattr(web_app, "key_check_limiter", RateLimiter(1, 60))
    monkeypatch.setattr(web_app, "check_keys", lambda credentials: {})
    assert _search(client).status_code == 200
    assert _search(client).status_code == 429
    assert client.post("/api/check-keys", json=KEYS).status_code == 200
    assert client.post("/api/check-keys", json=KEYS).status_code == 429


def test_page_and_static_files_have_security_headers(client):
    for path in ("/", "/static/app.js"):
        response = client.get(path)
        assert response.status_code == 200
        assert "script-src 'self'" in response.headers["content-security-policy"]


def test_rate_limiter_forgets_old_calls():
    now = [0.0]
    limiter = RateLimiter(1, 10, clock=lambda: now[0])
    assert limiter.allow("a") and not limiter.allow("a")
    assert limiter.allow("b")
    now[0] = 11
    assert limiter.allow("a")


def test_isolated_parser_reports_unreadable_and_scanned_pdfs():
    with pytest.raises(CVParseError, match="Could not open"):
        extract_text_isolated(b"%PDF-1.4 nonsense")
    blank = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    writer.write(blank)
    with pytest.raises(CVParseError, match="No extractable text"):
        extract_text_isolated(blank.getvalue())
