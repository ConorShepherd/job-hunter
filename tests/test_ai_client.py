from unittest.mock import Mock

import pytest
import requests

import ai_client
from ai_client import AIError, ask, strict_schema
from credentials import AIAccount
from cv_extraction import extract_job_criteria
from job_scoring import TOOL, score_jobs
from tests.test_job_scoring import _job

OPENAI = AIAccount("openai", "sk-visitor-key")
GOOGLE = AIAccount("google", "AIza-visitor-key")


def _openai_answer(text):
    return {"output": [
        {"type": "reasoning", "summary": []},
        {"type": "message", "content": [{"type": "output_text", "text": text}]},
    ]}


def _google_answer(text):
    return {"candidates": [{"content": {"parts": [{"text": "thinking", "thought": True}, {"text": text}]}}]}


ANSWERS = [(OPENAI, _openai_answer), (GOOGLE, _google_answer)]


@pytest.fixture
def replies(monkeypatch):
    """Queue (status, JSON) replies, and record the requests made."""
    queue, calls = [], []

    def request(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Mock(status_code=reply[0], json=lambda: reply[1])

    monkeypatch.setattr(ai_client.requests, "request", request)
    monkeypatch.setattr(ai_client.time, "sleep", lambda seconds: None)
    queue_and_calls = Mock(queue=queue, calls=calls)
    return queue_and_calls


@pytest.mark.parametrize("account, answer", ANSWERS)
def test_cv_criteria_come_back_the_same_from_every_provider(replies, account, answer):
    replies.queue.append((200, answer(
        '{"titles": ["Nurse"], "suggested_location": null, "suggested_country": "gb", "suggested_salary_min": null, '
        '"typed_location_country": "nz", "typed_location_is_whole_country": true}'
    )))
    criteria = extract_job_criteria("cv text", account, typed_location="New Zealand")

    assert criteria.titles == ["Nurse"]
    assert criteria.suggested_location is None
    assert (criteria.suggested_country, criteria.typed_country, criteria.typed_whole_country) == ("gb", "nz", True)
    assert "New Zealand" in str(replies.calls[0]["json"])


@pytest.mark.parametrize("account, answer", ANSWERS)
def test_jobs_are_scored_by_every_provider(replies, account, answer):
    replies.queue.append((200, answer('{"scores": [{"index": 0, "score": 81, "rationale": "fits"}]}')))
    assert [s.score for s in score_jobs("cv text", [_job("1")], account)] == [81]


def test_the_key_goes_only_in_a_header_and_openai_does_not_store_the_cv(replies):
    replies.queue.extend([(200, _openai_answer("{}")), (200, _google_answer("{}"))])
    for account in (OPENAI, GOOGLE):
        ask(account, "cv text", TOOL, 100)

    openai, google = replies.calls
    assert openai["headers"] == {"Authorization": "Bearer sk-visitor-key"}
    assert openai["json"]["store"] is False
    assert google["headers"] == {"x-goog-api-key": "AIza-visitor-key"}
    for call in replies.calls:
        assert "visitor-key" not in call["url"] + str(call["json"])
        assert call["allow_redirects"] is False


def test_openai_commentary_beside_the_answer_is_ignored(replies):
    def message(text, phase):
        return {"type": "message", "phase": phase, "content": [{"type": "output_text", "text": text}]}

    for output in (
        [message("Scoring now.", "commentary"), message('{"ok": 1}', "final_answer")],
        [message('{"ok": 1}', "final_answer"), message('{"ok": 2}', "commentary")],
    ):
        replies.queue.append((200, {"output": output}))
        assert ask(OPENAI, "p", TOOL, 100) == {"ok": 1}


def test_strict_schema_requires_everything_and_lets_optional_fields_be_null():
    original = {"type": "object", "required": ["a"], "properties": {
        "a": {"type": "array", "items": {"type": "object", "properties": {"x": {"type": "integer"}}}},
        "b": {"type": "string"},
    }}
    strict = strict_schema(original)
    assert strict["required"] == ["a", "b"]
    assert strict["additionalProperties"] is False
    assert strict["properties"]["b"]["type"] == ["string", "null"]
    assert strict["properties"]["a"]["items"]["additionalProperties"] is False
    assert original["properties"]["b"] == {"type": "string"}  # Claude still gets the original


def test_a_busy_provider_is_tried_again(replies):
    replies.queue.extend([(429, {}), (503, {}), (200, _google_answer('{"ok": 1}'))])
    assert ask(GOOGLE, "p", TOOL, 100) == {"ok": 1}


@pytest.mark.parametrize("account, reply, message, tries", [
    (OPENAI, (401, {"error": {"message": "Incorrect API key: sk-visitor-key"}}), "did not accept this key", 1),
    (OPENAI, (429, {"error": {"code": "insufficient_quota"}}), "no credit left", 1),
    (GOOGLE, (400, {"error": {"details": [{"reason": "API_KEY_INVALID"}]}}), "did not accept this key", 1),
    (GOOGLE, (403, {"error": {"message": "AIza-visitor-key lacks access"}}), r"\(403\).*lacks access", 1),
    (GOOGLE, (429, {"error": {"message": "Quota exceeded"}}), "usage limit.*Quota exceeded", 3),
    (GOOGLE, (200, {"promptFeedback": {"blockReason": "OTHER"}}), "complete answer", 1),
    (OPENAI, (200, _openai_answer('{"scores": [')), "complete answer", 1),
    (OPENAI, requests.ConnectionError("Bearer sk-visitor-key"), "Could not reach OpenAI", 1),
    (OPENAI, UnicodeEncodeError("latin-1", "\u2019", 0, 1, "sk-visitor-key"), "did not accept this key", 1),
])
def test_failures_are_explained_without_showing_the_key(replies, account, reply, message, tries):
    replies.queue.extend([reply] * 3)
    with pytest.raises(AIError, match=message) as caught:
        ask(account, "p", TOOL, 100)
    assert "visitor-key" not in str(caught.value)
    assert len(replies.calls) == tries
