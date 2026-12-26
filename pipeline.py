"""
The CV -> titles -> search -> dedupe -> score pipeline, shared by every entry point.

Nothing in here reads environment variables, the working directory, or a saved
profile: credentials, profile and cache are all passed in per call. That is what
lets one process serve several people without their keys or results mixing.
"""
from __future__ import annotations

import base64
import json
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional, Protocol

import cache as disk_cache
from adzuna_search import SUPPORTED_COUNTRIES as ADZUNA_COUNTRIES
from adzuna_search import AdzunaError, JobListing, search_jobs
from credentials import Credentials
from cv_extraction import JobCriteria, extract_job_criteria
from google_jobs_search import SUPPORTED_COUNTRIES as GOOGLE_JOBS_COUNTRIES
from google_jobs_search import GoogleJobsError
from google_jobs_search import search_jobs as google_jobs_search_jobs
from job_scoring import ScoredJob, score_jobs
from profile import Profile

DEFAULT_DISTANCE_MILES = 25  # Adzuna defaults to tight, near-exact matching otherwise
GOOGLE_JOBS_MAX_TITLES = 50  # safety ceiling only — well above cv_extraction.MAX_TITLES (15), so it
# doesn't restrict a normal run; raise cv_extraction.MAX_TITLES freely without needing to touch this too


class JobSource(Protocol):
    def search(
        self,
        title: str,
        salary_min: Optional[int],
        location: Optional[str],
        max_results: int,
        distance: Optional[int] = None,
    ) -> list[JobListing]:
        ...


class AdzunaSource:
    def __init__(self, app_id: str, app_key: str, country: str):
        self.app_id = app_id
        self.app_key = app_key
        self.country = country

    def search(self, title, salary_min, location, max_results, distance=None):
        return search_jobs(
            self.app_id,
            self.app_key,
            title,
            salary_min=salary_min,
            location=location,
            distance=distance,
            country=self.country,
            max_results=max_results,
        )


class SourceUnavailable(RuntimeError):
    """This source cannot answer any more searches in this run, so skip its remaining titles."""


class SharedAdzunaSource:
    """Adzuna on the site owner's key, which every visitor shares.

    Spends one request per title, asks `allow` before each one, and never passes
    on Adzuna's own error text, which is about the owner's account.
    """

    def __init__(self, app_id: str, app_key: str, country: str, allow: Callable[[], bool]):
        self.app_id = app_id
        self.app_key = app_key
        self.country = country
        self.allow = allow

    def search(self, title, salary_min, location, max_results, distance=None):
        # salary_min is ignored: here it is only a guess from the CV, perhaps in another currency.
        if not self.allow():
            raise SourceUnavailable("Adzuna's shared daily limit has been reached. Try again tomorrow.")
        try:
            return search_jobs(
                self.app_id, self.app_key, title, location=location, distance=distance, country=self.country,
                max_results=max_results, results_per_page=max_results, max_pages=1,
            )
        except AdzunaError as exc:
            if exc.status == 429:
                raise SourceUnavailable("Adzuna's shared limit has been reached. Try again later.") from None
            if exc.status in (401, 403):
                raise SourceUnavailable("Adzuna did not accept this site's key.") from None
            if exc.status is None:  # unreachable or hanging; every further title could wait a minute too
                raise SourceUnavailable("Adzuna could not be reached. Try again later.") from None
            raise AdzunaError("Adzuna could not run this search.") from None


class GoogleJobsSource:
    def __init__(self, api_key: str, country: Optional[str] = None):
        self.api_key = api_key
        self.country = country
        self._locations: dict[str, Optional[str]] = {}

    def search(self, title, salary_min, location, max_results, distance=None):
        listings = google_jobs_search_jobs(
            self.api_key,
            title,
            location=location,
            distance=distance,
            country=self.country,
            max_results=max_results,
            location_cache=self._locations,
        )
        if salary_min is None:
            return listings
        # Google Jobs has no reliable structured salary to filter on server-side;
        # apply the floor client-side, keeping listings with no salary data at all.
        return [j for j in listings if j.salary_min is None or j.salary_min >= salary_min]


def titles_for_source(source: JobSource, titles: list[str]) -> list[str]:
    if isinstance(source, GoogleJobsSource):
        return titles[:GOOGLE_JOBS_MAX_TITLES]
    return titles


def _listing_key(job: JobListing) -> tuple[str, str]:
    """Identify a listing across searches.

    A Google Jobs id is base64 JSON that can include details of the search, so the
    same job found under two titles gets two ids. Its htidocid names the job itself.
    """
    if job.source == "google_jobs":
        try:
            doc_id = json.loads(base64.b64decode(job.id + "=" * (-len(job.id) % 4)))["htidocid"]
        except (ValueError, KeyError, TypeError, RecursionError):
            doc_id = None
        if isinstance(doc_id, str) and doc_id:
            return (job.source, doc_id)
    return (job.source, job.id)


def dedupe(listings: list[JobListing]) -> list[JobListing]:
    seen = set()
    result = []
    for job in listings:
        key = _listing_key(job)
        if key in seen:
            continue
        seen.add(key)
        result.append(job)
    return result


def filter_excluded_companies(listings: list[JobListing], excluded_companies: list[str]) -> list[JobListing]:
    if not excluded_companies:
        return listings
    excluded_lower = [c.lower() for c in excluded_companies]
    return [job for job in listings if not any(ec in job.company.lower() for ec in excluded_lower)]


def resolve_salary_min(
    cli_salary_min: Optional[int],
    profile_salary_min: Optional[int],
    suggested_salary_min: Optional[int],
) -> Optional[int]:
    if cli_salary_min is not None:
        return cli_salary_min
    if profile_salary_min is not None:
        return profile_salary_min
    return suggested_salary_min


def resolve_country(cli_country: Optional[str], suggested_country: Optional[str]) -> str:
    return cli_country or suggested_country or "us"


def resolve_place(options: SearchOptions, criteria: JobCriteria) -> tuple[Optional[str], str]:
    """The (location, country) to search. A location of None means the whole country."""
    if options.location:
        country = options.country or criteria.typed_country
        if not country:
            raise SearchFailedError(
                f"Could not tell which country '{options.location}' is in. Choose a country and try again."
            )
        # "Georgia" with the United States chosen is the state, whatever Claude made of it.
        whole_country = criteria.typed_whole_country and criteria.typed_country == country
        return (None if whole_country else options.location), country
    home = "gb" if criteria.suggested_country == "uk" else criteria.suggested_country
    country = resolve_country(options.country, home)
    if home and country != home:
        return None, country  # the CV's town is in another country
    return criteria.suggested_location, country


def resolve_distance(cli_distance: Optional[int], profile_max_commute_miles: Optional[int]) -> int:
    if cli_distance is not None:
        return cli_distance
    if profile_max_commute_miles is not None:
        return profile_max_commute_miles
    return DEFAULT_DISTANCE_MILES


class SearchFailedError(RuntimeError):
    """Every search against every source failed, so there is nothing to show."""


@dataclass
class SearchOptions:
    location: Optional[str] = None
    salary_min: Optional[int] = None
    country: Optional[str] = None
    distance: Optional[int] = None
    max_results_per_title: int = 10
    score: bool = True


@dataclass
class SearchResult:
    criteria: JobCriteria
    listings: list[JobListing]
    scored: Optional[list[ScoredJob]] = None  # None when scoring was not requested
    warnings: list[str] = field(default_factory=list)
    location: Optional[str] = None  # where it searched; None means the whole country
    country: Optional[str] = None

    def rows(self) -> list[dict]:
        if self.scored is None:
            return [asdict(job) for job in self.listings]
        return [{**asdict(sj.job), "score": sj.score, "rationale": sj.rationale} for sj in self.scored]


def build_sources(
    credentials: Credentials, country: str, adzuna_allow: Optional[Callable[[], bool]] = None
) -> list[JobSource]:
    """One source per set of keys supplied that covers the country, so any single job board is enough."""
    sources: list[JobSource] = []
    adzuna_country = "gb" if country == "uk" else country
    if credentials.has_adzuna and adzuna_country in ADZUNA_COUNTRIES:
        keys = (credentials.adzuna_app_id, credentials.adzuna_app_key, adzuna_country)
        sources.append(SharedAdzunaSource(*keys, adzuna_allow) if adzuna_allow else AdzunaSource(*keys))
    if credentials.serpapi_key and country in GOOGLE_JOBS_COUNTRIES:
        sources.append(GoogleJobsSource(credentials.serpapi_key, country))
    return sources


def run_search(
    cv_text: str,
    credentials: Credentials,
    options: SearchOptions,
    profile: Optional[Profile] = None,
    use_cache: bool = False,
    progress: Callable[[str], None] = lambda message: None,
    adzuna_allow: Optional[Callable[[], bool]] = None,
) -> SearchResult:
    """Run the whole pipeline for one person.

    `use_cache` reads and writes the local disk cache, which holds CV-derived
    data, so it is off unless a single-user entry point asks for it.

    `adzuna_allow` marks the Adzuna key as shared between people. It is called
    before each Adzuna request and returns whether that request may be made.
    """
    credentials.require_for_cv_search()

    notes = profile.notes if profile else None
    cv_hash = disk_cache.cv_text_hash(cv_text, notes)
    criteria = _get_criteria(cv_text, credentials, notes, options.location, use_cache, progress)

    location, country = resolve_place(options, criteria)
    salary_min = resolve_salary_min(
        options.salary_min, profile.salary_min_override if profile else None, criteria.suggested_salary_min
    )
    distance = resolve_distance(options.distance, profile.max_commute_miles if profile else None)
    if location is None:
        distance = None  # a radius needs a centre
    progress(f"Extracted titles: {criteria.titles}")
    progress(
        f"Using location: {location!r}, salary_min: {salary_min!r}, country: {country!r}, distance (miles): {distance}"
    )

    found: list[JobListing] = []
    warnings: list[str] = []
    attempts = 0
    sources = build_sources(credentials, country, adzuna_allow)
    if not sources:
        if not credentials.serpapi_key and country in GOOGLE_JOBS_COUNTRIES:
            raise SearchFailedError(f"Adzuna does not cover this country ({country}). Add a SerpApi key to search it.")
        raise SearchFailedError(f"No available job board covers this country ({country}).")
    for source in sources:
        for title in titles_for_source(source, criteria.titles):
            attempts += 1
            progress(f"Searching {type(source).__name__} for '{title}'...")
            try:
                found.extend(
                    source.search(title, salary_min, location, options.max_results_per_title, distance=distance)
                )
            except (AdzunaError, GoogleJobsError) as exc:
                found.extend(getattr(exc, "partial", []))
                warnings.append(f"search for '{title}' failed: {exc}")
                progress(f"Warning: {warnings[-1]}")
            except SourceUnavailable as exc:
                warnings.append(str(exc))
                progress(f"Warning: {warnings[-1]}")
                break

    if len(warnings) == attempts and not found:
        raise SearchFailedError(f"every search failed. Last error: {warnings[-1]}")

    listings = dedupe(found)
    if profile:
        listings = filter_excluded_companies(listings, profile.excluded_companies)

    scored = None
    if options.score:
        scored = _get_scores(cv_text, cv_hash, listings, credentials, profile, use_cache, progress)
        if len(scored) < len(listings):
            warnings.append(f"{len(listings) - len(scored)} of {len(listings)} jobs could not be scored.")
    return SearchResult(criteria=criteria, listings=listings, scored=scored, warnings=warnings, location=location, country=country)


def _get_criteria(cv_text, credentials, notes, typed_location, use_cache, progress) -> JobCriteria:
    hashed = f"{cv_text}\n---LOCATION---\n{typed_location}" if typed_location else cv_text
    cv_hash = disk_cache.cv_text_hash(hashed, notes)
    cached = disk_cache.load_cached_criteria(cv_hash) if use_cache else None
    if cached is not None:
        progress("Using cached CV criteria (pass --no-cache to force re-extraction).")
        return cached
    criteria = extract_job_criteria(cv_text, credentials.anthropic_key, notes=notes, typed_location=typed_location)
    if use_cache:
        disk_cache.save_cached_criteria(cv_hash, criteria)
    return criteria


def _get_scores(cv_text, cv_hash, listings, credentials, profile, use_cache, progress) -> list[ScoredJob]:
    known = disk_cache.load_score_cache(cv_hash) if use_cache else {}
    scored: list[ScoredJob] = []
    to_score: list[JobListing] = []
    for job in listings:
        entry = known.get(f"{job.source}:{job.id}")
        if entry:
            scored.append(ScoredJob(job=job, score=entry["score"], rationale=entry["rationale"]))
        else:
            to_score.append(job)
    progress(f"{len(scored)} jobs already scored (cached), {len(to_score)} new to score.")

    if to_score:
        new = score_jobs(cv_text, to_score, credentials.anthropic_key, profile=profile, progress=progress)
        scored.extend(new)
        if use_cache:
            known.update({f"{s.job.source}:{s.job.id}": {"score": s.score, "rationale": s.rationale} for s in new})
            disk_cache.save_score_cache(cv_hash, known)
    return sorted(scored, key=lambda sj: sj.score, reverse=True)
