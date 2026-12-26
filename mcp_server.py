"""MCP server exposing Adzuna job search and CV-driven job discovery as tools."""
from __future__ import annotations

from dataclasses import asdict
from typing import Optional

from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer

from adzuna_search import AdzunaError, search_jobs
from credentials import Credentials, MissingCredentialsError
from cv_extraction import CVExtractionError
from cv_parser import CVParseError, extract_text
from job_scoring import JobScoringError
from pipeline import SearchFailedError, SearchOptions, run_search
from profile import load_profile

load_dotenv()

mcp = MCPServer("job-hunter")


@mcp.tool()
def search_adzuna_jobs(
    title: str,
    salary_min: Optional[int] = None,
    location: Optional[str] = None,
    distance: Optional[int] = None,
    country: str = "us",
    max_results: int = 20,
) -> list[dict]:
    """Search Adzuna for jobs matching a title, with an optional salary floor, location, and search radius in miles."""
    credentials = Credentials.from_env()
    if not credentials.has_adzuna:
        raise RuntimeError("Missing ADZUNA_APP_ID / ADZUNA_APP_KEY in the environment (.env).")
    try:
        listings = search_jobs(
            credentials.adzuna_app_id, credentials.adzuna_app_key, title,
            salary_min=salary_min, location=location, distance=distance,
            country=country, max_results=max_results,
        )
    except AdzunaError as exc:
        raise RuntimeError(str(exc)) from exc
    return [asdict(job) for job in listings]


@mcp.tool()
def find_jobs_from_cv(
    cv_path: str,
    location: Optional[str] = None,
    salary_min: Optional[int] = None,
    country: Optional[str] = None,
    distance: Optional[int] = None,
    max_results_per_title: int = 10,
    score: bool = True,
    use_cache: bool = True,
    html_output: Optional[str] = None,
) -> list[dict]:
    """
    Parse a CV PDF, have Claude infer search titles/location/country/salary floor,
    search every job source that has keys set (Adzuna and/or Google Jobs via
    SerpApi, the latter capped to the top few titles to protect its more
    limited quota) for each title, dedupe the results, apply any saved
    profile.json (commute radius, salary floor, excluded companies), and
    (by default) rank them by fit against the CV. Explicit location/salary_min/
    country/distance override the CV-derived and profile-derived suggestions.
    Repeat calls with the same CV and job reuse cached extraction/scoring instead
    of re-calling Claude. If html_output is set, also writes a sortable/
    filterable HTML report to that path (the returned list is unaffected).
    """
    try:
        result = run_search(
            extract_text(cv_path),
            Credentials.from_env(),
            SearchOptions(
                location=location,
                salary_min=salary_min,
                country=country,
                distance=distance,
                max_results_per_title=max_results_per_title,
                score=score,
            ),
            profile=load_profile(),
            use_cache=use_cache,
        )
    except (MissingCredentialsError, CVParseError, CVExtractionError, SearchFailedError, JobScoringError) as exc:
        raise RuntimeError(str(exc)) from exc

    rows = result.rows()
    if html_output:
        from html_report import write_report

        write_report(rows, path=html_output, title="Job Matches")
    return rows


if __name__ == "__main__":
    mcp.run()
