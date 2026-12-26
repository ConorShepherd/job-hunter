"""
Upload a CV, get relevant jobs back.

Turns a CV PDF into a set of candidate job titles (plus a suggested location,
country, and salary floor) via an AI model, runs each title through every enabled
job source, and returns one merged, deduped list of listings — optionally
ranked by fit. A saved profile.json (see setup_profile.py) supplies commute
radius, salary floor, and excluded companies without re-typing them each run.

Usage:
    python find_jobs.py --cv resume.pdf
    python find_jobs.py --cv resume.pdf --location "Austin, TX" --salary-min 150000 --json
    python find_jobs.py --cv resume.pdf --score
"""
from __future__ import annotations

import argparse
import json
import sys

from dotenv import load_dotenv

from adzuna_search import print_table
from credentials import Credentials, MissingCredentialsError
from cv_extraction import CVExtractionError
from cv_parser import CVParseError, extract_text
from job_scoring import JobScoringError, ScoredJob
from pipeline import SearchFailedError, SearchOptions, run_search
from profile import load_profile


def print_scored_table(scored: list[ScoredJob]) -> None:
    if not scored:
        print("No results found.")
        return
    for sj in scored:
        job = sj.job
        salary = ""
        if job.salary_min or job.salary_max:
            lo = f"${job.salary_min:,.0f}" if job.salary_min else "?"
            hi = f"${job.salary_max:,.0f}" if job.salary_max else "?"
            salary = f" [{lo} - {hi}]"
        print(f"[{sj.score}] {job.title} @ {job.company}{salary}")
        print(f"  {job.location} | posted {job.created[:10]}")
        print(f"  {sj.rationale}")
        print(f"  {job.url}")
        print()


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description="Find jobs matching your CV.")
    parser.add_argument("--cv", required=True, help="Path to your CV (PDF)")
    parser.add_argument("--location", default=None, help="Override the CV-suggested location")
    parser.add_argument("--salary-min", type=int, default=None, help="Override the CV-suggested/profile salary floor")
    parser.add_argument("--country", default=None, help="Override the CV-suggested Adzuna country code (falls back to 'us')")
    parser.add_argument("--distance", type=int, default=None, help="Override the profile/default search radius in miles")
    parser.add_argument("--max-results-per-title", type=int, default=10, help="Max results per searched title, per source")
    parser.add_argument("--score", action="store_true", help="Rank results by fit against the CV using your AI key")
    parser.add_argument("--no-cache", action="store_true", help="Bypass the CV-criteria and job-score caches")
    parser.add_argument("--json", action="store_true", help="Output raw JSON instead of a table")
    parser.add_argument("--html", action="store_true", help="Write a sortable/filterable HTML report instead of printing")
    parser.add_argument("--html-output", default="results.html", help="Path for --html output (default: results.html)")
    args = parser.parse_args()

    credentials = Credentials.from_env()
    profile = load_profile()
    if profile is None:
        print("No profile.json found — run setup_profile.py to save commute/salary/exclusion preferences.", file=sys.stderr)

    try:
        credentials.require_for_cv_search()
        result = run_search(
            extract_text(args.cv),
            credentials,
            SearchOptions(
                location=args.location,
                salary_min=args.salary_min,
                country=args.country,
                distance=args.distance,
                max_results_per_title=args.max_results_per_title,
                score=args.score,
            ),
            profile=profile,
            use_cache=not args.no_cache,
            progress=lambda message: print(message, file=sys.stderr),
        )
    except (MissingCredentialsError, CVParseError, CVExtractionError, SearchFailedError, JobScoringError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    if not result.listings:
        print("No results found.", file=sys.stderr)
        return

    rows = result.rows()
    if args.html:
        from html_report import write_report

        write_report(rows, path=args.html_output, title="Job Matches")
        print(f"Wrote {len(rows)} results to {args.html_output}", file=sys.stderr)
    elif args.json:
        print(json.dumps(rows, indent=2))
    elif result.scored is not None:
        print_scored_table(result.scored)
    else:
        print_table(result.listings)


if __name__ == "__main__":
    main()
