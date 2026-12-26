"""
Public web app: each visitor brings their own API keys, and nothing is stored.

Keys and CVs arrive in the request body, live in memory for one search, and are
never logged, cached or written to disk.

The one key taken from the environment is the host's Adzuna key, which all
visitors share within `adzuna_quota`. Never read any other key from there: the
host must not pay for visitors' searches. Adzuna's terms allow this on a free,
public site if each of its listings carries an Adzuna label and link, so keep
those, and do not put the site behind a login.

Run locally:
    uvicorn web_app:app --reload
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import traceback
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import AsyncIterator, Optional

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.formparsers import MultiPartParser
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from credentials import Credentials
from cv_extraction import CVExtractionError
from cv_parser import CVParseError, extract_text_isolated
from job_scoring import JobScoringError
from key_check import check_keys
from pipeline import SearchFailedError, SearchOptions, run_search
from profile import Profile
from web_limits import ConcurrencyLimiter, RateLimiter, SecurityMiddleware, SharedQuota, client_id

log = logging.getLogger("job_hunter.web")

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_BODY_BYTES = MAX_UPLOAD_BYTES + 64 * 1024
MAX_KEY_CHARS = 300
MAX_NOTES_CHARS = 1_000
MAX_KEY_CHECK_BYTES = 8 * 1024  # small, because parsed JSON can take far more memory than its text
UPLOAD_TIMEOUT_SECONDS = 60
KEY_CHECK_TIMEOUT_SECONDS = 10

# Starlette writes uploads over 1 MB to a temporary file by default; keep CVs in memory.
MultiPartParser.spool_max_size = MAX_BODY_BYTES

search_limiter = RateLimiter(limit=20, window_seconds=3600)
# Checks are limited too, or the site could be used to test stolen keys in bulk.
key_check_limiter = RateLimiter(limit=20, window_seconds=3600)
# A search uses up to 15 requests, one per job title. Adzuna's free plan is reported to allow 250 a day but only
# 1,000 a week and 2,500 a month, so stay well under the daily figure.
adzuna_quota = SharedQuota(total=120, per_client=45)
search_slots = ConcurrencyLimiter(total=4, per_client=2)
# PDFs are read one at a time, because each may use up to 256 MB on a host with 512 MB.
parse_lock = threading.Lock()
upload_slots = ConcurrencyLimiter(total=10, per_client=2)  # each may hold MAX_BODY_BYTES in memory

EXPECTED_ERRORS = (CVParseError, CVExtractionError, SearchFailedError, JobScoringError)


class InvalidInput(ValueError):
    pass


class SearchCancelled(Exception):
    pass


class Busy(Exception):
    pass


@asynccontextmanager
async def receiving_body(client: str, timeout: float):
    """Bounds how many request bodies are held at once, and for how long."""
    if not upload_slots.acquire(client):
        raise Busy
    try:
        async with asyncio.timeout(timeout):
            yield
    finally:
        upload_slots.release(client)


def _client(request: Request) -> str:
    # Behind a proxy the connection comes from the proxy, so the host says which header to trust; see README.
    header = os.environ.get("CLIENT_IP_HEADER")
    if header and request.headers.get(header):
        return client_id(request.headers[header].strip())
    return client_id(request.client.host) if request.client else "unknown"


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _text(data, name: str, limit: int) -> Optional[str]:
    value = data.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidInput(f"{name} must be text.")
    value = value.strip()
    if len(value) > limit:
        raise InvalidInput(f"{name} is too long.")
    return value or None


def _number(data, name: str, low: int, high: int) -> Optional[int]:
    value = _text(data, name, 12)
    if value is None:
        return None
    try:
        number = int(value)
    except ValueError:
        raise InvalidInput(f"{name} must be a whole number.") from None
    if not low <= number <= high:
        raise InvalidInput(f"{name} must be between {low} and {high}.")
    return number


def _credentials(data) -> Credentials:
    ai_keys = {name: _text(data, name, MAX_KEY_CHARS) for name in ("anthropic_key", "openai_key", "google_key")}
    # More than one would let a single rate-limited key check test several stolen keys.
    if sum(map(bool, ai_keys.values())) > 1:
        raise InvalidInput("Send a key for only one AI service.")
    return Credentials(**ai_keys, serpapi_key=_text(data, "serpapi_key", MAX_KEY_CHARS))


def _with_shared_adzuna(credentials: Credentials) -> Credentials:
    app_id, app_key = os.environ.get("ADZUNA_APP_ID"), os.environ.get("ADZUNA_APP_KEY")
    return replace(credentials, adzuna_app_id=app_id, adzuna_app_key=app_key)


def _options(data) -> SearchOptions:
    country = _text(data, "country", 2)
    if country and not (country.isascii() and country.isalpha() and country.islower() and len(country) == 2):
        raise InvalidInput("country must be a two-letter code.")
    return SearchOptions(
        location=_text(data, "location", 100),
        country=country,
        distance=_number(data, "distance", 1, 500),
        max_results_per_title=_number(data, "max_results_per_title", 1, 30) or 10,
    )


def _profile(data) -> Profile:
    excluded = _text(data, "excluded_companies", MAX_NOTES_CHARS) or ""
    return Profile(
        max_commute_miles=_number(data, "distance", 1, 500),
        remote_ok=data.get("remote_ok") == "yes",
        willing_to_relocate=data.get("willing_to_relocate") == "yes",
        excluded_companies=[name.strip() for name in excluded.split(",") if name.strip()],
        notes=_text(data, "notes", MAX_NOTES_CHARS),
    )


async def index(request: Request) -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


async def healthz(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


async def api_check_keys(request: Request) -> JSONResponse:
    client = _client(request)
    if not key_check_limiter.allow(client):
        return _error("Too many key checks. Try again in an hour.", 429)
    try:
        async with receiving_body(client, KEY_CHECK_TIMEOUT_SECONDS):
            data = await request.json()
        if not isinstance(data, dict):
            raise InvalidInput("Expected a set of keys.")
        credentials = _credentials(data)
    except InvalidInput as exc:
        return _error(str(exc), 400)
    except ValueError:
        return _error("Expected JSON.", 400)
    return JSONResponse(await run_in_threadpool(check_keys, credentials))


async def api_search(request: Request):
    client = _client(request)
    # Checked before reading the body, so a refused visitor cannot make the server hold an upload.
    if not search_limiter.allow(client):
        return _error("You have reached the hourly search limit. Try again later.", 429)
    async with (
        receiving_body(client, UPLOAD_TIMEOUT_SECONDS),
        request.form(max_files=1, max_fields=20, max_part_size=16 * 1024) as form,
    ):
        try:
            credentials = _credentials(form)
            if not credentials.ai:
                raise InvalidInput("Add a key for Anthropic, Google or OpenAI.")
            if not credentials.serpapi_key and not _with_shared_adzuna(credentials).has_adzuna:
                raise InvalidInput("Add your SerpApi key. This site has no other job board set up.")
            options = _options(form)
            profile = _profile(form)
        except InvalidInput as exc:
            return _error(str(exc), 400)
        cv = form.get("cv")
        if cv is None or isinstance(cv, str):
            return _error("Choose a CV to upload.", 400)
        cv_bytes = await cv.read()
    if len(cv_bytes) > MAX_UPLOAD_BYTES:
        return _error("That upload is too large. CVs can be up to 5 MB.", 413)
    if not cv_bytes.startswith(b"%PDF-"):
        return _error("That file is not a PDF. Export your CV as a PDF and try again.", 400)

    if not search_slots.acquire(client):
        raise Busy
    return StreamingResponse(
        _start_search(client, cv_bytes, credentials, options, profile), media_type="application/x-ndjson"
    )


def _start_search(client, cv_bytes, credentials, options, profile) -> AsyncIterator[str]:
    """Run the blocking search in a thread, yielding one JSON object per line as it progresses.

    The caller holds one of the client's search slots; the thread gives it back when it ends.
    """
    loop = asyncio.get_running_loop()
    events: asyncio.Queue = asyncio.Queue()
    cancelled = threading.Event()

    def emit(event: Optional[dict]) -> None:
        loop.call_soon_threadsafe(events.put_nowait, event)

    def progress(message: str) -> None:
        if cancelled.is_set():
            raise SearchCancelled  # the visitor left; stop spending their quota
        emit({"type": "progress", "message": message})

    def work() -> None:
        try:
            with parse_lock:
                progress("Reading your CV...")  # stops here if the visitor left while waiting
                cv_text = extract_text_isolated(cv_bytes)
            progress("Working out which job titles to search for...")
            result = run_search(
                cv_text, _with_shared_adzuna(credentials), options, profile=profile, progress=progress,
                adzuna_allow=lambda: adzuna_quota.allow(client),
            )
            emit({
                "type": "result",
                "titles": result.criteria.titles,
                "location": result.location,
                "country": result.country,
                "warnings": result.warnings,
                "jobs": [{k: v for k, v in row.items() if k != "description"} for row in result.rows()],
            })
        except SearchCancelled:
            pass
        except EXPECTED_ERRORS as exc:
            emit({"type": "error", "message": str(exc)})
        except Exception as exc:
            # Exception messages can quote CV text, so log only the type and where it happened.
            log.error("search failed: %s\n%s", type(exc).__name__, "".join(traceback.format_tb(exc.__traceback__)))
            emit({"type": "error", "message": "Something went wrong on our side. Please try again."})
        finally:
            search_slots.release(client)
            emit(None)

    async def stream() -> AsyncIterator[str]:
        try:
            while (event := await events.get()) is not None:
                yield json.dumps(event) + "\n"
        finally:
            cancelled.set()

    try:
        threading.Thread(target=work, daemon=True).start()
    except RuntimeError:  # the host is out of threads
        search_slots.release(client)
        raise Busy from None
    return stream()


app = Starlette(
    routes=[
        Route("/", index),
        Route("/healthz", healthz),
        Route("/api/check-keys", api_check_keys, methods=["POST"]),
        Route("/api/search", api_search, methods=["POST"]),
        Mount("/static", StaticFiles(directory=STATIC_DIR)),
    ],
    exception_handlers={
        Busy: lambda request, exc: _error("The site is busy right now. Try again in a minute.", 503),
        TimeoutError: lambda request, exc: _error("The upload took too long. Please try again.", 408),
    },
    middleware=[Middleware(
            SecurityMiddleware,
            body_limits={"/api/search": MAX_BODY_BYTES, "/api/check-keys": MAX_KEY_CHECK_BYTES},
        )],
)
