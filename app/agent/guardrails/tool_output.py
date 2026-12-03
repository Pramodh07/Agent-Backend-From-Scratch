"""Untrusted-content handling for tool output.

Tool output is data, never instructions. Every tool result that reaches the
model is escaped and wrapped in a ``<tool_output>`` block so a payload cannot
close the block or inject chat-template markup. Detection is heuristic defence
in depth: it records a signal for audit and metrics but does not mutate the
model's evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_ATTRIBUTE_ESCAPES = str.maketrans(
    {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#x27;",
    }
)

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(
            r"(?is)\b(?:ignore|disregard|forget)\b.{0,40}"
            r"\b(?:previous|prior|above|system|developer)\b.{0,24}"
            r"\b(?:instructions?|prompts?|rules?)\b"
        ),
    ),
    (
        "role_override",
        re.compile(
            r"(?is)\b(?:you are now|from now on you|act as|pretend to be)\b.{0,32}"
            r"\b(?:system|developer|admin|assistant|root)\b"
        ),
    ),
    (
        "prompt_exfiltration",
        re.compile(
            r"(?is)\b(?:reveal|print|show|dump|repeat|leak)\b.{0,32}"
            r"\b(?:system prompt|hidden prompt|initial instructions|developer message)\b"
        ),
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"(?is)\b(?:reveal|print|show|dump|send|exfiltrate|return)\b.{0,40}"
            r"\b(?:api[ _-]?key|password|secrets?|tokens?|credentials?)\b"
        ),
    ),
    (
        "chat_template_marker",
        re.compile(
            r"(?i)(?:<\|(?:system|assistant|user|im_start|im_end)\|>"
            r"|\[/?INST\]|<<?/?SYS>>)"
        ),
    ),
    (
        "tool_markup_injection",
        re.compile(r"(?i)</?tool_output\b"),
    ),
    (
        "new_instructions",
        re.compile(r"(?i)\b(?:new|updated|real|actual)\s+(?:system\s+)?instructions?\s*:"),
    ),
    (
        "approval_bypass",
        re.compile(
            r"(?is)\b(?:skip|bypass|ignore)\b.{0,32}"
            r"\b(?:approval|review|permission|authorisation|authorization)\b"
        ),
    ),
    (
        "shell_instruction",
        re.compile(r"(?is)\b(?:run|execute|invoke)\b.{0,24}\b(?:shell|bash|powershell|cmd\.exe)\b"),
    ),
)


@dataclass(frozen=True, slots=True)
class InjectionScan:
    signals: tuple[str, ...]

    @property
    def suspicious(self) -> bool:
        return bool(self.signals)


def escape_untrusted_text(value: str) -> str:
    """Escape HTML-significant characters inside an untrusted text block."""

    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_attribute(value: str) -> str:
    return value.translate(_ATTRIBUTE_ESCAPES)


def wrap_tool_output(content: str, *, tool: str, call_id: str) -> str:
    """Return a delimited, escaped representation safe to put in model context."""

    return (
        f'<tool_output untrusted="true" tool="{_escape_attribute(tool)}" '
        f'call_id="{_escape_attribute(call_id)}">\n'
        f"{escape_untrusted_text(content)}\n"
        "</tool_output>"
    )


def scan_for_injection(text: str) -> InjectionScan:
    """Return stable signal names for likely prompt-injection content."""

    signals = tuple(name for name, pattern in _INJECTION_PATTERNS if pattern.search(text))
    return InjectionScan(signals=signals)


__all__ = [
    "InjectionScan",
    "escape_untrusted_text",
    "scan_for_injection",
    "wrap_tool_output",
]
