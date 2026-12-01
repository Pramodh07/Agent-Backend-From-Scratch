"""Input guardrails: normalise text, enforce size, reject empty input."""

from __future__ import annotations

import re

from app.core.errors import BadRequest, PayloadTooLarge

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_text(value: str, *, max_chars: int, field: str) -> str:
    cleaned = _CONTROL_CHARS.sub("", value).strip()
    if not cleaned:
        raise BadRequest(f"{field} must not be empty", code="input_empty")
    if len(cleaned) > max_chars:
        raise PayloadTooLarge(
            f"{field} exceeds the {max_chars} character limit", code="input_too_large"
        )
    return cleaned


def sanitize_input(value: str, max_chars: int) -> str:
    return sanitize_text(value, max_chars=max_chars, field="input")


def sanitize_title(value: str | None, max_chars: int = 200) -> str:
    if value is None:
        return "Untitled conversation"
    return sanitize_text(value, max_chars=max_chars, field="title")
