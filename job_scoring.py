"""Score job listings against a CV using an AI model, for ranking by fit."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from adzuna_search import JobListing
from ai_client import AIError, ask
from credentials import AIAccount
from profile import Profile

MAX_JOBS_TO_SCORE = 40  # batch size per AI call — large result sets are split into multiple batches, not truncated

TOOL = {
    "name": "score_jobs",
    "description": "Score each job listing's fit for a candidate given their CV, 0-100, with a one-sentence rationale.",
    "input_schema": {
        "type": "object",
        "properties": {
            "scores": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "index": {"type": "integer", "description": "The job listing's 'index' field, copied exactly from the input."},
                        "score": {"type": "integer", "description": "Fit score from 0 (poor fit) to 100 (excellent fit)."},
                        "rationale": {"type": "string", "description": "One sentence explaining the score."},
                    },
                    "required": ["index", "score", "rationale"],
                },
            },
        },
        "required": ["scores"],
    },
}


@dataclass
class ScoredJob:
    job: JobListing
    score: int
    rationale: str


class JobScoringError(RuntimeError):
    pass


def _preferences_block(profile: Optional[Profile]) -> str:
    if profile is None:
        return ""
    lines = []
    if profile.max_commute_miles is not None:
        lines.append(f"Maximum acceptable commute: {profile.max_commute_miles} miles")
    lines.append(f"Remote roles acceptable: {'yes' if profile.remote_ok else 'no'}")
    lines.append(f"Willing to relocate: {'yes' if profile.willing_to_relocate else 'no'}")
    if profile.notes:
        lines.append(f"Additional notes: {profile.notes}")
    return "\n\nCandidate preferences (weigh these alongside CV fit):\n" + "\n".join(f"- {l}" for l in lines)


def score_jobs(
    cv_text: str,
    listings: list[JobListing],
    ai: AIAccount,
    profile: Optional[Profile] = None,
    progress: Callable[[str], None] = lambda message: None,
) -> list[ScoredJob]:
    if not listings:
        return []

    scored: list[ScoredJob] = []
    for i in range(0, len(listings), MAX_JOBS_TO_SCORE):
        batch = listings[i : i + MAX_JOBS_TO_SCORE]
        progress(f"Scoring jobs {i + 1} to {i + len(batch)} of {len(listings)}...")
        try:
            scored.extend(_score_batch(ai, cv_text, batch, profile))
        except JobScoringError:
            if not scored:
                raise
            break  # keep what is already paid for; the caller can see that some are missing

    scored.sort(key=lambda sj: sj.score, reverse=True)
    return scored


def _score_batch(
    ai: AIAccount,
    cv_text: str,
    listings: list[JobListing],
    profile: Optional[Profile],
) -> list[ScoredJob]:
    job_summaries = [
        {
            "index": i,
            "title": job.title,
            "company": job.company,
            "location": job.location,
            "salary_min": job.salary_min,
            "salary_max": job.salary_max,
            "salary_text": job.salary_text,
            "description": job.description[:500],
        }
        for i, job in enumerate(listings)
    ]

    prompt = (
        "Here is a candidate's CV, followed by a list of job listings. "
        "Score each listing's fit for this candidate."
        f"{_preferences_block(profile)}\n\n"
        f"CV:\n{cv_text}\n\nJob listings:\n{job_summaries}"
    )
    try:
        entries = ask(ai, prompt, TOOL, max_tokens=8192).get("scores")
    except AIError as exc:
        raise JobScoringError(str(exc)) from exc

    # Output can be cut short or malformed; skip bad entries instead of losing the good ones.
    scores_by_index = {
        s["index"]: s
        for s in (entries if isinstance(entries, list) else [])
        if isinstance(s, dict)
        and isinstance(s.get("index"), int)
        and isinstance(s.get("score"), int)
        and isinstance(s.get("rationale"), str)
    }

    return [
        ScoredJob(job=job, score=scores_by_index[i]["score"], rationale=scores_by_index[i]["rationale"])
        for i, job in enumerate(listings)
        if i in scores_by_index
    ]
