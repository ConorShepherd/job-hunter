"""Turn CV text into structured job search criteria using Claude."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

import anthropic

MODEL = "claude-haiku-4-5-20251001"
MAX_TITLES = 15  # each title = one full paginated Adzuna call; cap keeps free-tier calls in check

TYPED_LOCATION_FIELDS = {
    "typed_location_country": {
        "type": "string",
        "description": (
            "Lowercase two-letter ISO country code ('gb' for the UK) of the place the candidate typed as their "
            "search location. Take its best-known meaning: 'New Zealand' is the country, not a hamlet of that "
            "name. Use the CV's country only to choose between similarly well-known places, or for a place you "
            "don't recognise. Use 'none' if it is not a place within one country, such as 'Europe' or 'Remote'."
        ),
    },
    "typed_location_is_whole_country": {
        "type": "boolean",
        "description": "True if the typed location names an entire country rather than somewhere inside it.",
    },
}


def _build_tool(max_titles: int, typed_location: bool = False) -> dict:
    tool = {
        "name": "extract_search_criteria",
        "description": (
            "Extract job search titles, a candidate's likely job-search location and country, "
            "and a reasonable minimum salary floor from a CV."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "titles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        f"Up to {max_titles} distinct job titles or search-engine queries this candidate "
                        "should search for, most relevant first. Use as many as are genuinely distinct "
                        "and relevant — don't pad with near-duplicates just to hit the limit."
                    ),
                },
                "suggested_location": {
                    "type": "string",
                    "description": "Candidate's likely job search location, e.g. 'Seattle, WA'. Omit if not determinable.",
                },
                "suggested_country": {
                    "type": "string",
                    "description": (
                        "Lowercase two-letter Adzuna country code matching suggested_location's country, "
                        "e.g. 'us', 'gb', 'au', 'ca', 'de'. Omit if not determinable."
                    ),
                },
                "suggested_salary_min": {
                    "type": "integer",
                    "description": (
                        "A reasonable minimum annual salary floor, in the local currency implied by the "
                        "candidate's location (do not convert to USD), given the candidate's experience level. "
                        "Omit if not determinable."
                    ),
                },
            },
            "required": ["titles"],
        },
    }
    if typed_location:
        tool["input_schema"]["properties"].update(TYPED_LOCATION_FIELDS)
        tool["input_schema"]["required"].extend(TYPED_LOCATION_FIELDS)
    return tool


@dataclass
class JobCriteria:
    titles: list[str]
    suggested_location: Optional[str]
    suggested_country: Optional[str]
    suggested_salary_min: Optional[int]
    typed_country: Optional[str] = None  # of the location the candidate typed; None if it is not in one country
    typed_whole_country: bool = False


class CVExtractionError(RuntimeError):
    pass


def extract_job_criteria(
    cv_text: str,
    api_key: str,
    max_titles: int = MAX_TITLES,
    notes: Optional[str] = None,
    typed_location: Optional[str] = None,
) -> JobCriteria:
    prompt = f"Extract job search criteria from this CV:\n\n{cv_text}"
    if notes:
        prompt += (
            "\n\nAdditional guidance from the candidate — use this to broaden or adjust which "
            f"titles you choose, not just what's literally in the CV:\n{notes}"
        )

    if typed_location:
        prompt += (
            "\n\nThe candidate typed this as the location to search. It does not change the other fields, "
            f"which still describe the CV:\n{typed_location}"
        )

    client = anthropic.Anthropic(api_key=api_key)
    try:
        response = client.messages.create(
            model=MODEL,
            max_tokens=1024,
            tools=[_build_tool(max_titles, bool(typed_location))],
            tool_choice={"type": "tool", "name": "extract_search_criteria"},
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.APIError as exc:
        raise CVExtractionError(f"Claude API error: {exc}") from exc

    tool_use = next(block for block in response.content if block.type == "tool_use")
    data = tool_use.input
    titles = data.get("titles") or []
    if not titles:
        raise CVExtractionError("Claude did not return any job titles from the CV")

    typed_country = str(data.get("typed_location_country") or "").strip().lower()
    if not re.fullmatch(r"[a-z]{2}", typed_country):
        typed_country = None

    return JobCriteria(
        titles=titles[:max_titles],
        suggested_location=data.get("suggested_location"),
        suggested_country=data.get("suggested_country"),
        suggested_salary_min=data.get("suggested_salary_min"),
        typed_country=typed_country,
        typed_whole_country=data.get("typed_location_is_whole_country") is True,
    )
