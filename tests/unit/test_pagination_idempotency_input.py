from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.agent.guardrails.input import sanitize_input, sanitize_text, sanitize_title
from app.core.errors import BadRequest, PayloadTooLarge
from app.core.pagination import decode_cursor, encode_cursor
from app.services.idempotency import canonical_request_hash


def test_cursor_roundtrip() -> None:
    created_at = datetime.now(UTC).replace(microsecond=123456)
    resource_id = uuid.uuid4()
    encoded = encode_cursor(created_at, resource_id)
    decoded = decode_cursor(encoded)
    assert decoded.created_at == created_at
    assert decoded.id == resource_id


def test_cursor_is_urlsafe_and_opaque() -> None:
    encoded = encode_cursor(datetime.now(UTC), uuid.uuid4())
    assert "=" not in encoded
    assert "|" not in encoded


@pytest.mark.parametrize("value", ["", "!!!", "not-base64", "bm90LWEtY3Vyc29y"])
def test_invalid_cursor_raises_bad_request(value: str) -> None:
    with pytest.raises(BadRequest) as exc_info:
        decode_cursor(value)
    assert exc_info.value.code == "invalid_cursor"


def test_request_hash_is_canonical_and_sensitive() -> None:
    conversation_id = uuid.uuid4()
    kwargs = {
        "conversation_id": conversation_id,
        "input_text": "hello",
        "max_steps": 10,
        "token_budget": 1000,
        "model": "fake-model",
    }
    first = canonical_request_hash(**kwargs)
    assert first == canonical_request_hash(**kwargs)
    assert len(first) == 64
    assert first != canonical_request_hash(**{**kwargs, "input_text": "hello!"})
    assert first != canonical_request_hash(**{**kwargs, "max_steps": 11})
    assert first != canonical_request_hash(**{**kwargs, "conversation_id": uuid.uuid4()})


def test_sanitize_input_strips_control_chars_and_whitespace() -> None:
    assert sanitize_input("  hello\x00\x07 world\n", 100) == "hello world"
    assert sanitize_input("line1\nline2\ttab", 100) == "line1\nline2\ttab"


def test_sanitize_input_rejects_empty() -> None:
    with pytest.raises(BadRequest) as exc_info:
        sanitize_input("  \x00\x01 ", 100)
    assert exc_info.value.code == "input_empty"


def test_sanitize_input_rejects_too_long() -> None:
    with pytest.raises(PayloadTooLarge) as exc_info:
        sanitize_input("x" * 11, 10)
    assert exc_info.value.code == "input_too_large"


def test_sanitize_title_defaults_and_limits() -> None:
    assert sanitize_title(None) == "Untitled conversation"
    assert sanitize_title("  Demo  ") == "Demo"
    with pytest.raises(BadRequest):
        sanitize_title("   ")


def test_sanitize_text_uses_field_name() -> None:
    with pytest.raises(BadRequest) as exc_info:
        sanitize_text("", max_chars=10, field="question")
    assert "question" in exc_info.value.message


def test_cursor_timezone_is_preserved() -> None:
    timestamp = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    decoded = decode_cursor(encode_cursor(timestamp + timedelta(days=1), uuid.uuid4()))
    assert decoded.created_at.utcoffset() is not None
