import io
import json
import re
import subprocess
import threading

import pytest
from pypdf import PdfWriter
from starlette.testclient import TestClient

import web_app
from adzuna_search import JobListing
from cv_extraction import JobCriteria
from cv_parser import CVParseError, extract_text_isolated
from adzuna_search import SUPPORTED_COUNTRIES as ADZUNA_COUNTRIES
from google_jobs_search import SUPPORTED_COUNTRIES as GOOGLE_COUNTRIES
from job_scoring import ScoredJob
from pipeline import SearchFailedError, SearchResult
from web_limits import ConcurrencyLimiter, RateLimiter, SharedQuota, client_id

KEYS = {"anthropic_key": "ann-anthropic", "serpapi_key": "ann-serpapi"}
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
    return SearchResult(JobCriteria(["Engineer"], None, None, None), [job], [ScoredJob(job, 90, "fits")])


def test_search_uses_the_visitors_keys_and_preferences(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "host-key")
    monkeypatch.setenv("SERPAPI_API_KEY", "host-key")
    monkeypatch.setenv("ADZUNA_APP_ID", "host-adzuna-id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "host-adzuna-key")
    monkeypatch.setattr(web_app, "adzuna_quota", SharedQuota(1, 1))
    seen = {}

    def run_search(cv_text, credentials, options, profile, progress, adzuna_allow, use_cache=False):
        seen.update(credentials=credentials, options=options, profile=profile, use_cache=use_cache)
        seen["allowed"] = [adzuna_allow(), adzuna_allow()]
        progress("working")
        return _result()

    monkeypatch.setattr(web_app, "run_search", run_search)
    response = _search(client, {**KEYS, "adzuna_app_id": "x", "adzuna_app_key": "x", "country": "gb", "distance": "40", "excluded_companies": "Foo, Bar"})
    events = _events(response)

    assert seen["credentials"].anthropic_key == "ann-anthropic"
    assert seen["credentials"].serpapi_key == "ann-serpapi"
    assert seen["credentials"].adzuna_app_id == "host-adzuna-id"  # the shared key, never the visitor's
    assert seen["credentials"].adzuna_app_key == "host-adzuna-key"
    assert seen["allowed"] == [True, False]
    assert seen["options"].country == "gb"
    assert seen["profile"].max_commute_miles == 40
    assert seen["profile"].excluded_companies == ["Foo", "Bar"]
    assert seen["use_cache"] is False
    assert events[-1]["type"] == "result"
    assert events[-1]["jobs"][0]["score"] == 90
    assert "ann-" not in response.text and "host-" not in response.text


@pytest.mark.parametrize("name, provider", [("openai_key", "openai"), ("google_key", "google")])
def test_search_accepts_an_openai_or_google_key_instead(client, monkeypatch, name, provider):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "host-key")
    seen = {}
    monkeypatch.setattr(web_app, "run_search", lambda cv, credentials, *a, **kw: seen.update(ai=credentials.ai) or _result())
    assert _events(_search(client, {name: "ann-ai", "serpapi_key": "ann-serpapi"}))[-1]["type"] == "result"
    assert (seen["ai"].provider, seen["ai"].key) == (provider, "ann-ai")
    assert "ann-ai" not in repr(seen["ai"])


@pytest.mark.parametrize(
    "data, cv, message",
    [
        ({"serpapi_key": "s"}, PDF, "Anthropic, Google or OpenAI"),
        ({"anthropic_key": "a"}, PDF, "SerpApi key"),
        ({**KEYS, "openai_key": "o"}, PDF, "only one AI service"),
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


def test_serpapi_key_is_optional_when_the_site_has_adzuna(client, monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "host-id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "host-key")
    monkeypatch.setattr(web_app, "run_search", lambda *a, **kw: _result())
    response = _search(client, {"anthropic_key": "a", "serpapi_key": ""})
    assert _events(response)[-1]["type"] == "result"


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
    monkeypatch.setattr(web_app, "search_slots", ConcurrencyLimiter(1, 1))
    monkeypatch.setattr(web_app, "run_search", lambda *a, **kw: _result())
    assert _search(client).status_code == 200
    assert _search(client).status_code == 200
    web_app.search_slots.acquire("someone else")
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


def test_shared_quota_caps_each_client_and_the_total():
    now = [0.0]
    quota = SharedQuota(total=3, per_client=2, clock=lambda: now[0])
    assert [quota.allow("a") for _ in range(3)] == [True, True, False]
    assert [quota.allow("b") for _ in range(2)] == [True, False]
    now[0] = 86401
    assert quota.allow("b")


def test_isolated_parser_reports_unreadable_and_scanned_pdfs():
    with pytest.raises(CVParseError, match="Could not open"):
        extract_text_isolated(b"%PDF-1.4 nonsense")
    blank = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    writer.write(blank)
    with pytest.raises(CVParseError, match="No extractable text"):
        extract_text_isolated(blank.getvalue())


def _pdf_with_text(characters):
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(200, 200)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf (" + b"a" * characters + b") Tj ET")
    page[NameObject("/Contents")] = content
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_isolated_parser_limits_text_inside_the_child():
    assert extract_text_isolated(_pdf_with_text(100)) == "a" * 100
    with pytest.raises(CVParseError, match="too long"):
        extract_text_isolated(_pdf_with_text(50_000))


def test_limits_apply_before_the_upload_is_read(client, monkeypatch):
    monkeypatch.setattr(web_app, "search_limiter", RateLimiter(0, 60))
    assert _search(client, cv=PDF + b"x" * web_app.MAX_BODY_BYTES).status_code == 429


def test_uploads_are_capped_and_slots_released(client, monkeypatch):
    monkeypatch.setattr(web_app, "upload_slots", ConcurrencyLimiter(1, 1))
    assert _search(client, cv=b"nope").status_code == 400
    assert _search(client, cv=PDF + b"x" * web_app.MAX_BODY_BYTES).status_code == 413
    web_app.upload_slots.acquire("someone else")
    assert _search(client).status_code == 503


def test_stalled_uploads_time_out(monkeypatch):
    import asyncio

    monkeypatch.setattr(web_app, "UPLOAD_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(web_app, "search_limiter", RateLimiter(100, 60))
    sent = []

    async def receive():
        await asyncio.sleep(5)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "method": "POST", "path": "/api/search", "raw_path": b"/api/search", "query_string": b"",
        "headers": [(b"content-type", b"multipart/form-data; boundary=x")], "client": ("1.2.3.4", 1),
        "http_version": "1.1", "scheme": "http", "server": ("test", 80), "root_path": "",
    }
    asyncio.run(web_app.app(scope, receive, send))
    assert sent[0]["status"] == 408


def test_client_id_groups_ipv6_by_network():
    assert client_id("2001:db8::1") == client_id("2001:db8::ffff")
    assert client_id("2001:db8::1") != client_id("2001:db8:0:1::1")
    assert client_id("::ffff:1.2.3.4") == client_id("1.2.3.4") == "1.2.3.4"


def test_visitors_are_told_apart_by_the_configured_header(client, monkeypatch):
    monkeypatch.setattr(web_app, "key_check_limiter", RateLimiter(1, 60))
    monkeypatch.setattr(web_app, "check_keys", lambda credentials: {})

    def check(address, **headers):
        return client.post("/api/check-keys", json=KEYS, headers={"CF-Connecting-IP": address, **headers}).status_code

    assert check("1.1.1.1") == 200
    assert check("2.2.2.2") == 429  # ignored unless the host opts in
    monkeypatch.setenv("CLIENT_IP_HEADER", "CF-Connecting-IP")
    assert check("1.1.1.1") == 200
    assert check("1.1.1.1", **{"X-Forwarded-For": "9.9.9.9"}) == 429
    assert check("2.2.2.2") == 200


def test_page_offers_exactly_the_supported_countries():
    script = (web_app.STATIC_DIR / "app.js").read_text(encoding="utf-8")
    block = script.split("const COUNTRIES = (")[1].split(")")[0]
    assert set(re.findall(r"\b[a-z]{2}\b", block)) == (GOOGLE_COUNTRIES | ADZUNA_COUNTRIES) - {"uk"}


def test_concurrency_limiter_caps_each_client_and_the_total():
    limiter = ConcurrencyLimiter(total=3, per_client=2)
    assert limiter.acquire("a") and limiter.acquire("a")
    assert not limiter.acquire("a")
    assert limiter.acquire("b")
    assert not limiter.acquire("c")
    limiter.release("a")
    assert limiter.acquire("c")


def test_key_checks_accept_only_small_bodies(client, monkeypatch):
    monkeypatch.setattr(web_app, "check_keys", lambda credentials: pytest.fail("should not check"))
    response = client.post("/api/check-keys", json={"serpapi_key": "x", "j": [[]] * 5000})
    assert response.status_code == 413


def test_noisy_pdfs_cannot_fill_the_servers_memory(monkeypatch):
    real_run = subprocess.run
    outputs = []

    def run(*args, **kwargs):
        outputs.append(real_run(*args, **kwargs))
        return outputs[-1]

    monkeypatch.setattr("cv_parser.subprocess.run", run)
    with pytest.raises(CVParseError):
        extract_text_isolated(b"%PDF-1.4 " + b"nonsense " * 1000)
    assert outputs[0].stderr is None
    assert len(outputs[0].stdout) <= 500


def test_abandoned_uploads_are_not_parsed(monkeypatch):
    import asyncio

    monkeypatch.setattr(web_app, "parse_lock", threading.Lock())
    monkeypatch.setattr(web_app, "search_slots", ConcurrencyLimiter(1, 1))
    monkeypatch.setattr(web_app, "extract_text_isolated", lambda data: pytest.fail("should not parse"))

    async def visit_and_leave():
        web_app.search_slots.acquire("a")
        web_app.parse_lock.acquire()
        stream = web_app._start_search("a", PDF, None, None, None)
        waiting = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0.05)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        web_app.parse_lock.release()
        for _ in range(100):
            if web_app.search_slots.acquire("a"):
                return True
            await asyncio.sleep(0.02)

    assert asyncio.run(visit_and_leave())
