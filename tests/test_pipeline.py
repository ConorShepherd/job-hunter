import base64
import json
from unittest.mock import Mock

import pytest
import requests

from adzuna_search import AdzunaError, JobListing
from credentials import Credentials
from cv_extraction import JobCriteria
from google_jobs_search import GoogleJobsError
from job_scoring import ScoredJob
from pipeline import (
    DEFAULT_DISTANCE_MILES,
    GOOGLE_JOBS_MAX_TITLES,
    AdzunaSource,
    GoogleJobsSource,
    SearchFailedError,
    SearchOptions,
    build_sources,
    dedupe,
    filter_excluded_companies,
    resolve_country,
    resolve_distance,
    resolve_place,
    resolve_salary_min,
    run_search,
    titles_for_source,
)


def _job(job_id, source="adzuna", company="Acme"):
    return JobListing(
        title="Engineer",
        company=company,
        location="Remote",
        salary_min=100000,
        salary_max=120000,
        created="2026-01-01T00:00:00Z",
        url=f"https://example.com/{job_id}",
        description="desc",
        id=job_id,
        source=source,
    )


def test_dedupe_removes_same_source_duplicates():
    jobs = [_job("1"), _job("2"), _job("1")]

    result = dedupe(jobs)

    assert [j.id for j in result] == ["1", "2"]


def test_dedupe_keeps_first_seen_order():
    jobs = [_job("2"), _job("1"), _job("2")]

    result = dedupe(jobs)

    assert [j.id for j in result] == ["2", "1"]


def _google_id(**fields):
    return base64.b64encode(json.dumps(fields).encode()).decode().rstrip("=")


def test_dedupe_recognises_a_google_job_found_by_two_searches():
    jobs = [
        _job(_google_id(htidocid="job-a", fc="search 1"), source="google_jobs"),
        _job(_google_id(htidocid="job-a", fc="search two"), source="google_jobs"),
        _job(_google_id(htidocid="job-b", fc="search two"), source="google_jobs"),
        _job("not base64 json", source="google_jobs"),
    ]

    assert dedupe(jobs) == [jobs[0], jobs[2], jobs[3]]


def test_dedupe_does_not_collide_ids_across_sources():
    jobs = [_job("1", source="adzuna"), _job("1", source="google_jobs")]

    result = dedupe(jobs)

    assert len(result) == 2


def test_filter_excluded_companies_removes_matches_case_insensitively():
    jobs = [_job("1", company="MegaCorp"), _job("2", company="Acme")]

    result = filter_excluded_companies(jobs, ["megacorp"])

    assert [j.id for j in result] == ["2"]


def test_filter_excluded_companies_no_exclusions_returns_all():
    jobs = [_job("1"), _job("2")]

    result = filter_excluded_companies(jobs, [])

    assert result == jobs


def _place(location=None, country=None, home="gb", **typed):
    criteria = JobCriteria(["Engineer"], "Cheltenham", home, None, **typed)
    return resolve_place(SearchOptions(location=location, country=country), criteria)


def test_a_typed_place_decides_the_country():
    assert _place("New Zealand", typed_country="nz", typed_whole_country=True) == (None, "nz")
    assert _place("Auckland", typed_country="nz") == ("Auckland", "nz")
    assert _place("Leeds", typed_country="gb") == ("Leeds", "gb")


def test_a_chosen_country_wins_over_the_typed_place():
    assert _place("Cambridge", "us", typed_country="gb") == ("Cambridge", "us")
    assert _place("Georgia", "us", typed_country="ge", typed_whole_country=True) == ("Georgia", "us")
    assert _place("New Zealand", "nz", typed_country="nz", typed_whole_country=True) == (None, "nz")


def test_a_typed_place_in_no_single_country_is_reported():
    with pytest.raises(SearchFailedError, match="Europe"):
        _place("Europe")


def test_without_a_typed_place_the_cv_decides():
    assert _place() == ("Cheltenham", "gb")
    assert _place(country="nz") == (None, "nz")
    assert _place(country="gb", home="uk") == ("Cheltenham", "gb")
    assert _place(country="us", home=None) == ("Cheltenham", "us")


def test_resolve_salary_min_prefers_cli_value_including_zero():
    assert resolve_salary_min(0, 100000, 90000) == 0


def test_resolve_salary_min_falls_back_to_profile():
    assert resolve_salary_min(None, 100000, 90000) == 100000


def test_resolve_salary_min_falls_back_to_suggestion_when_no_profile():
    assert resolve_salary_min(None, None, 90000) == 90000


def test_resolve_country_prefers_cli_value():
    assert resolve_country("us", "gb") == "us"


def test_resolve_country_falls_back_to_suggestion():
    assert resolve_country(None, "gb") == "gb"


def test_resolve_country_defaults_to_us():
    assert resolve_country(None, None) == "us"


def test_resolve_distance_prefers_cli_value():
    assert resolve_distance(50, 20) == 50


def test_resolve_distance_falls_back_to_profile():
    assert resolve_distance(None, 20) == 20


def test_resolve_distance_falls_back_to_default():
    assert resolve_distance(None, None) == DEFAULT_DISTANCE_MILES


def test_titles_for_source_caps_google_jobs():
    titles = [f"Title {i}" for i in range(GOOGLE_JOBS_MAX_TITLES + 3)]
    source = GoogleJobsSource("fake-key")

    assert titles_for_source(source, titles) == titles[:GOOGLE_JOBS_MAX_TITLES]


def test_titles_for_source_does_not_cap_other_sources():
    titles = [f"Title {i}" for i in range(GOOGLE_JOBS_MAX_TITLES + 3)]
    source = AdzunaSource("id", "key", "us")

    assert titles_for_source(source, titles) == titles


def test_google_jobs_source_filters_by_salary_min_client_side(monkeypatch):
    jobs = [
        JobListing(title="A", company="Acme", location="X", salary_min=60000, salary_max=70000,
                   created="", url="u1", description="", id="1", source="google_jobs"),
        JobListing(title="B", company="Acme", location="X", salary_min=30000, salary_max=40000,
                   created="", url="u2", description="", id="2", source="google_jobs"),
        JobListing(title="C", company="Acme", location="X", salary_min=None, salary_max=None,
                   created="", url="u3", description="", id="3", source="google_jobs"),
    ]
    monkeypatch.setattr("pipeline.google_jobs_search_jobs", lambda *a, **kw: jobs)

    source = GoogleJobsSource("fake-key")
    result = source.search("engineer", 50000, "London", 10)

    # keeps the job above the floor and the job with unknown salary; drops the one below
    assert {j.id for j in result} == {"1", "3"}


CRITERIA = JobCriteria(titles=["Engineer"], suggested_location=None, suggested_country="gb", suggested_salary_min=None)


def _patch_claude(monkeypatch, keys_seen):
    def extract(cv_text, api_key, notes=None, typed_location=None):
        keys_seen.append(api_key)
        return CRITERIA

    def score(cv_text, listings, api_key, profile=None, progress=None):
        keys_seen.append(api_key)
        return [ScoredJob(job=job, score=int(job.id), rationale="r") for job in listings]

    monkeypatch.setattr("pipeline.extract_job_criteria", extract)
    monkeypatch.setattr("pipeline.score_jobs", score)


def test_run_search_uses_only_the_keys_it_is_given(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "owner-key")
    monkeypatch.setenv("ADZUNA_APP_KEY", "owner-key")
    monkeypatch.setenv("SERPAPI_API_KEY", "owner-key")
    keys_seen = []
    _patch_claude(monkeypatch, keys_seen)

    def adzuna(app_id, app_key, title, **kwargs):
        keys_seen.extend([app_id, app_key])
        return [_job("1"), _job("2")]

    monkeypatch.setattr("pipeline.search_jobs", adzuna)

    for person in ("ann", "bob"):
        keys_seen.clear()
        result = run_search("cv", Credentials(person, person, person), SearchOptions())
        assert set(keys_seen) == {person}
        assert [row["score"] for row in result.rows()] == [2, 1]


def test_run_search_writes_nothing_to_disk_by_default(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _patch_claude(monkeypatch, [])
    monkeypatch.setattr("pipeline.search_jobs", lambda *a, **kw: [_job("1")])

    run_search("cv", Credentials("a", "b", "c"), SearchOptions())

    assert list(tmp_path.iterdir()) == []


def test_run_search_reuses_cached_scores_when_asked(monkeypatch, tmp_path):
    monkeypatch.setattr("cache.CRITERIA_DIR", str(tmp_path / "criteria"))
    monkeypatch.setattr("cache.SCORES_DIR", str(tmp_path / "scores"))
    keys_seen = []
    _patch_claude(monkeypatch, keys_seen)
    monkeypatch.setattr("pipeline.search_jobs", lambda *a, **kw: [_job("1")])

    first = run_search("cv", Credentials("a", "b", "c"), SearchOptions(), use_cache=True)
    keys_seen.clear()
    second = run_search("cv", Credentials("a", "b", "c"), SearchOptions(), use_cache=True)

    assert keys_seen == []
    assert second.rows() == first.rows()


def test_run_search_works_with_only_google_jobs(monkeypatch):
    _patch_claude(monkeypatch, [])
    monkeypatch.setattr("pipeline.google_jobs_search_jobs", lambda *a, **kw: [_job("1", source="google_jobs")])

    result = run_search("cv", Credentials("a", serpapi_key="s"), SearchOptions(score=False))

    assert [job.source for job in result.listings] == ["google_jobs"]


def test_run_search_raises_when_every_search_fails(monkeypatch):
    _patch_claude(monkeypatch, [])
    monkeypatch.setattr("pipeline.search_jobs", Mock(side_effect=AdzunaError("bad key")))

    with pytest.raises(SearchFailedError, match="bad key"):
        run_search("cv", Credentials("a", "b", "c"), SearchOptions())


def test_run_search_keeps_jobs_found_before_a_search_failed(monkeypatch):
    _patch_claude(monkeypatch, [])

    def google(*args, **kwargs):
        error = GoogleJobsError("SerpApi error 429")
        error.partial = [_job("7", source="google_jobs")]
        raise error

    monkeypatch.setattr("pipeline.google_jobs_search_jobs", google)

    result = run_search("cv", Credentials(anthropic_key="a", serpapi_key="s"), SearchOptions())

    assert [sj.job.id for sj in result.scored] == ["7"]
    assert "429" in result.warnings[0]


def _shared_run(monkeypatch, country="nz", allow=lambda: True, criteria=CRITERIA, options=None):
    monkeypatch.setattr("pipeline.extract_job_criteria", lambda *a, **kw: criteria)
    credentials = Credentials("anthropic", "owner-adzuna-id", "owner-adzuna-key", "serp")
    options = options or SearchOptions(country=country, score=False)
    return run_search("cv", credentials, options, adzuna_allow=allow)


def test_only_job_boards_that_cover_the_country_are_searched():
    credentials = Credentials("a", "b", "c", "d")

    def names(country):
        return [type(source).__name__ for source in build_sources(credentials, country)]

    assert names("nz") == ["AdzunaSource"]
    assert names("jp") == ["GoogleJobsSource"]
    assert names("gb") == names("uk") == ["AdzunaSource", "GoogleJobsSource"]
    assert build_sources(credentials, "uk")[0].country == "gb"
    assert names("ie") == []


def test_a_country_no_board_covers_is_reported(monkeypatch):
    with pytest.raises(SearchFailedError, match="covers this country"):
        _shared_run(monkeypatch, country="ie")


def test_choosing_another_country_drops_the_cvs_town(monkeypatch):
    calls = []
    monkeypatch.setattr("pipeline.search_jobs", lambda *a, **kw: calls.append(kw) or [])
    criteria = JobCriteria(["Engineer"], "Cheltenham", "gb", 50000)

    _shared_run(monkeypatch, criteria=criteria)
    _shared_run(monkeypatch, criteria=criteria, options=SearchOptions(country="nz", location="Auckland", score=False))

    assert (calls[0]["location"], calls[0]["distance"]) == (None, None)
    assert (calls[1]["location"], calls[1]["distance"]) == ("Auckland", DEFAULT_DISTANCE_MILES)
    assert "salary_min" not in calls[0]


def test_shared_adzuna_spends_one_request_per_title_and_stops_at_the_limit(monkeypatch):
    requests_made = []

    def get(url, params, timeout):
        requests_made.append(url)
        results = [{"id": f"{len(requests_made)}-{i}", "title": "Engineer"} for i in range(params["results_per_page"])]
        return Mock(status_code=200, ok=True, json=lambda: {"count": 900, "results": results})

    monkeypatch.setattr("adzuna_search.requests.get", get)
    left = iter([True, True, False])
    criteria = JobCriteria(["A", "B", "C", "D"], None, "nz", None)

    result = _shared_run(
        monkeypatch, allow=lambda: next(left), criteria=criteria,
        options=SearchOptions(country="nz", max_results_per_title=30, score=False),
    )

    assert len(requests_made) == 2
    assert len(result.listings) == 60
    assert len(result.warnings) == 1 and "daily limit" in result.warnings[0]


@pytest.mark.parametrize("status, attempts", [(429, 1), (401, 1), (500, 2)])
def test_shared_adzuna_errors_say_nothing_about_the_owners_account(monkeypatch, status, attempts):
    calls = []

    def get(url, params, timeout):
        calls.append(url)
        return Mock(status_code=status, ok=False, text="account owner@example.com")

    monkeypatch.setattr("adzuna_search.requests.get", get)
    criteria = JobCriteria(["A", "B"], None, "nz", None)

    with pytest.raises(SearchFailedError) as error:
        _shared_run(monkeypatch, criteria=criteria)

    assert len(calls) == attempts
    assert "owner" not in str(error.value) and "ADZUNA_APP" not in str(error.value)


def test_shared_adzuna_stops_after_one_timeout(monkeypatch):
    calls = []

    def get(url, params, timeout):
        calls.append(url)
        raise requests.Timeout("slow")

    monkeypatch.setattr("adzuna_search.requests.get", get)

    with pytest.raises(SearchFailedError, match="could not be reached"):
        _shared_run(monkeypatch, criteria=JobCriteria(["A", "B"], None, "nz", None))

    assert len(calls) == 1


def test_typed_location_reaches_claude_and_the_job_board(monkeypatch):
    seen = {}

    def extract(cv_text, api_key, notes=None, typed_location=None):
        seen["typed"] = typed_location
        return JobCriteria(["Engineer"], "Cheltenham", "gb", None, "nz", True)

    def adzuna(app_id, app_key, title, **kwargs):
        seen.update(kwargs)
        return [_job("1")]

    monkeypatch.setattr("pipeline.extract_job_criteria", extract)
    monkeypatch.setattr("pipeline.search_jobs", adzuna)

    result = run_search(
        "cv", Credentials("a", "b", "c", "d"), SearchOptions(location="New Zealand", score=False),
        adzuna_allow=lambda: True,
    )

    assert seen["typed"] == "New Zealand"
    assert (seen["country"], seen["location"], seen["distance"]) == ("nz", None, None)
    assert (result.country, result.location) == ("nz", None)


def test_without_serpapi_the_visitor_is_told_which_key_would_help(monkeypatch):
    monkeypatch.setattr("pipeline.extract_job_criteria", lambda *a, **kw: CRITERIA)
    credentials = Credentials("anthropic", "id", "key")

    with pytest.raises(SearchFailedError, match="Add a SerpApi key"):
        run_search("cv", credentials, SearchOptions(country="jp", score=False))
    with pytest.raises(SearchFailedError, match="No available job board"):
        run_search("cv", credentials, SearchOptions(country="ie", score=False))
