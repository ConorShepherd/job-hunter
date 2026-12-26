import base64
import json
from unittest.mock import Mock

import pytest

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
    dedupe,
    filter_excluded_companies,
    resolve_country,
    resolve_distance,
    resolve_location,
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


def test_resolve_location_prefers_cli_value():
    assert resolve_location("Austin", "Seattle") == "Austin"


def test_resolve_location_falls_back_to_suggestion():
    assert resolve_location(None, "Seattle") == "Seattle"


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
    def extract(cv_text, api_key, notes=None):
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
