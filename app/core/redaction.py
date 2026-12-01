"""Secret and PII redaction used by structured logs and persisted events.

Redaction is best-effort defense in depth: the hard controls keep secrets out of
model context in the first place, but a model can echo a secret it observed.
All strings that cross the logging/event boundary pass through here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, Final

_REDACTED: Final = "[REDACTED:{kind}]"

_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("api_key", re.compile(r"\bsk_(?:live|test)_[A-Za-z0-9_-]{8,}")),
    ("openai_key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}")),
    ("bearer", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "credential",
        re.compile(
            r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|client[_-]?secret)"
            r"\s*[:=]\s*[\"']?[^\s\"',}]{6,}"
        ),
    ),
)
_EMAIL: Final = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

_state: dict[str, Any] = {"emails": False, "secrets": ()}


def configure_redaction(*, redact_emails: bool, extra_secrets: Iterable[str] = ()) -> None:
    """Configure process-wide redaction (called once at startup)."""

    _state["emails"] = redact_emails
    _state["secrets"] = tuple(s for s in extra_secrets if len(s) >= 4)


def redact_text(text: str) -> str:
    for kind, pattern in _PATTERNS:
        text = pattern.sub(_REDACTED.format(kind=kind), text)
    for secret in _state["secrets"]:
        if secret and secret in text:
            text = text.replace(secret, _REDACTED.format(kind="secret"))
    if _state["emails"]:
        text = _EMAIL.sub(_REDACTED.format(kind="email"), text)
    return text


def redact_value(value: Any) -> Any:
    """Recursively redact strings inside JSON-compatible values."""

    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {str(k): redact_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(item) for item in value]
    return value
