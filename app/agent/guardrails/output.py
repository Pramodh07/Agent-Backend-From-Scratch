"""Final-answer enforcement.

The model must return exactly one JSON object with ``answer``, ``sources`` and
``confidence``. Anything else is a validation error that the loop feeds back to
the model a bounded number of times before failing the run.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

MAX_ANSWER_CHARS = 8000
MAX_SOURCES = 20
MAX_SOURCE_CHARS = 500
MAX_VALIDATION_MESSAGE_CHARS = 500


class FinalAnswerError(ValueError):
    """The model response is not a valid final answer."""


class FinalAnswer(BaseModel):
    answer: str = Field(min_length=1, max_length=MAX_ANSWER_CHARS)
    sources: list[str] = Field(default_factory=list, max_length=MAX_SOURCES)
    confidence: Literal["low", "medium", "high"]

    @field_validator("answer")
    @classmethod
    def _answer_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("answer must not be blank")
        return value

    @field_validator("sources")
    @classmethod
    def _bounded_sources(cls, value: list[str]) -> list[str]:
        for source in value:
            if len(source) > MAX_SOURCE_CHARS:
                raise ValueError(f"each source must be at most {MAX_SOURCE_CHARS} characters")
        return value


def _compact_validation_error(error: ValidationError) -> str:
    parts: list[str] = []
    for item in error.errors()[:5]:
        location = ".".join(str(part) for part in item["loc"]) or "response"
        parts.append(f"{location}: {item['msg']}")
    message = "; ".join(parts) or str(error)
    return message[:MAX_VALIDATION_MESSAGE_CHARS]


def parse_final_answer(text: str) -> FinalAnswer:
    """Parse and validate a final answer, raising :class:`FinalAnswerError`."""

    stripped = text.strip()
    if not stripped:
        raise FinalAnswerError("response was empty")
    try:
        decoded: Any = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise FinalAnswerError(f"response is not valid JSON: {exc.msg}") from exc
    if not isinstance(decoded, dict):
        raise FinalAnswerError("final answer must be a JSON object")
    try:
        return FinalAnswer.model_validate(decoded)
    except ValidationError as exc:
        raise FinalAnswerError(_compact_validation_error(exc)) from exc
