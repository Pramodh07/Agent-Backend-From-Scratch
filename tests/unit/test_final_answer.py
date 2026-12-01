from __future__ import annotations

import pytest

from app.agent.guardrails.output import (
    MAX_ANSWER_CHARS,
    MAX_SOURCE_CHARS,
    FinalAnswerError,
    parse_final_answer,
)


def test_parse_valid_final_answer() -> None:
    answer = parse_final_answer('{"answer": "42", "sources": ["docs/a.md"], "confidence": "high"}')
    assert answer.answer == "42"
    assert answer.sources == ["docs/a.md"]
    assert answer.confidence == "high"


def test_parse_accepts_missing_sources() -> None:
    answer = parse_final_answer('{"answer": "ok", "confidence": "low"}')
    assert answer.sources == []


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ("", "empty"),
        ("not json", "not valid JSON"),
        ("[]", "JSON object"),
        ('{"answer": "", "confidence": "high"}', "answer"),
        ('{"answer": "x", "confidence": "certain"}', "confidence"),
        ('{"answer": "x"}', "confidence"),
        ('{"answer": "x", "confidence": "high", "sources": "nope"}', "sources"),
        ('{"answer": "x", "confidence": "high", "sources": [1]}', "sources"),
    ],
)
def test_invalid_final_answers_raise(payload: str, fragment: str) -> None:
    with pytest.raises(FinalAnswerError) as exc_info:
        parse_final_answer(payload)
    assert fragment in str(exc_info.value)


def test_markdown_fences_are_rejected() -> None:
    payload = '```json\n{"answer": "x", "confidence": "high"}\n```'
    with pytest.raises(FinalAnswerError):
        parse_final_answer(payload)


def test_bounds_are_enforced() -> None:
    with pytest.raises(FinalAnswerError):
        parse_final_answer(
            '{"answer": "' + ("x" * (MAX_ANSWER_CHARS + 1)) + '", "confidence": "high"}'
        )
    with pytest.raises(FinalAnswerError):
        parse_final_answer(
            '{"answer": "x", "confidence": "high", "sources": ["'
            + ("s" * (MAX_SOURCE_CHARS + 1))
            + '"]}'
        )
