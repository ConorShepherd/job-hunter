import traceback

import pytest
import requests

import adzuna_search
import google_jobs_search
from credentials import Credentials, MissingCredentialsError, redact

SECRET = "s3cret-key"


def test_repr_never_shows_keys():
    assert SECRET not in repr(Credentials(SECRET, SECRET, SECRET, SECRET))


@pytest.mark.parametrize(
    "credentials, missing",
    [
        (Credentials(adzuna_app_id="i", adzuna_app_key="k"), "Anthropic"),
        (Credentials(anthropic_key="a"), "job board"),
        (Credentials(anthropic_key="a", adzuna_app_id="i"), "job board"),
    ],
)
def test_require_for_cv_search_names_what_is_missing(credentials, missing):
    with pytest.raises(MissingCredentialsError, match=missing):
        credentials.require_for_cv_search()


def test_redact_ignores_unset_secrets():
    assert redact(f"bad key {SECRET}", None, "", SECRET) == "bad key [redacted]"


@pytest.mark.parametrize(
    "search, error",
    [
        (lambda: adzuna_search.search_jobs("id", SECRET, "x"), adzuna_search.AdzunaError),
        (lambda: google_jobs_search.search_jobs(SECRET, "x"), google_jobs_search.GoogleJobsError),
    ],
)
def test_network_errors_do_not_leak_keys(monkeypatch, search, error):
    def fail(url, params, timeout):
        raise requests.ConnectionError(f"failed: {url}?{params}")

    monkeypatch.setattr("requests.get", fail)

    with pytest.raises(error) as caught:
        search()
    assert SECRET not in "".join(traceback.format_exception(caught.value))
