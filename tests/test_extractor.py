from types import SimpleNamespace
from unittest.mock import MagicMock

import anthropic
import pytest

from tracker.extractor import ExtractionError, classify_and_extract
from tracker.models import CandidateEmail, ExtractionResult


def _candidate(body_text: str = "We received your application for Acme.") -> CandidateEmail:
    c = CandidateEmail(
        message_id="msg-1",
        thread_id="thread-1",
        sender="no-reply@greenhouse.io",
        subject="Your application to Acme Corp",
        date_header="Mon, 1 Jan 2026 12:00:00 -0800",
        internal_date_ms=1_700_000_000_000,
        match_strength="strong",
        match_reasons=["sender matches known ATS domain"],
    )
    c.body_text = body_text
    return c


def test_classify_and_extract_returns_parsed_output():
    expected = ExtractionResult(
        is_application_confirmation=True,
        confidence="high",
        company="Acme",
        role="Software Engineering Intern",
        date_applied="2026-01-01",
        location="Remote",
        source_ats="Greenhouse",
        reasoning="Clear application confirmation.",
    )
    client = MagicMock()
    client.messages.parse.return_value = SimpleNamespace(
        stop_reason="end_turn", parsed_output=expected
    )

    result = classify_and_extract(client, "claude-sonnet-5", _candidate())

    assert result == expected
    client.messages.parse.assert_called_once()
    _, kwargs = client.messages.parse.call_args
    assert kwargs["output_format"] is ExtractionResult
    assert kwargs["model"] == "claude-sonnet-5"


def test_classify_and_extract_requires_body_text():
    candidate = _candidate()
    candidate.body_text = None
    client = MagicMock()
    with pytest.raises(ValueError):
        classify_and_extract(client, "claude-sonnet-5", candidate)


def test_classify_and_extract_treats_refusal_as_non_confirmation():
    client = MagicMock()
    client.messages.parse.return_value = SimpleNamespace(
        stop_reason="refusal", parsed_output=None
    )

    result = classify_and_extract(client, "claude-sonnet-5", _candidate())

    assert result.is_application_confirmation is False
    assert result.confidence == "low"


def test_classify_and_extract_wraps_api_status_error():
    client = MagicMock()
    client.messages.parse.side_effect = anthropic.APIStatusError(
        message="boom",
        response=MagicMock(status_code=500, headers={}),
        body=None,
    )

    with pytest.raises(ExtractionError):
        classify_and_extract(client, "claude-sonnet-5", _candidate())


def test_classify_and_extract_raises_on_missing_parsed_output():
    client = MagicMock()
    client.messages.parse.return_value = SimpleNamespace(
        stop_reason="max_tokens", parsed_output=None
    )

    with pytest.raises(ExtractionError):
        classify_and_extract(client, "claude-sonnet-5", _candidate())
