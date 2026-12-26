import mcp_server
from pipeline import SearchResult


def test_find_jobs_from_cv_passes_env_credentials_to_the_pipeline(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "mine")
    monkeypatch.setattr(mcp_server, "extract_text", lambda path: "cv text")
    monkeypatch.setattr(mcp_server, "load_profile", lambda: None)
    seen = {}

    def run_search(cv_text, credentials, options, profile, use_cache):
        seen.update(cv_text=cv_text, key=credentials.anthropic_key, score=options.score)
        return SearchResult(criteria=None, listings=[])

    monkeypatch.setattr(mcp_server, "run_search", run_search)

    assert mcp_server.find_jobs_from_cv("cv.pdf", score=False) == []
    assert seen == {"cv_text": "cv text", "key": "mine", "score": False}
