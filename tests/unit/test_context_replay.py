from __future__ import annotations

import uuid
from datetime import UTC, datetime

from app.agent.context import (
    build_system_prompt,
    estimate_tokens,
    message_tokens,
    replay_run_events,
)
from app.agent.events import EventType
from app.agent.llm.base import ChatMessage, ToolCall
from app.agent.prompts import SYSTEM_PROMPT, validation_retry_message
from app.db.models.run_event import RunEvent


def _event(seq: int, event_type: EventType, payload: dict[str, object]) -> RunEvent:
    return RunEvent(
        id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        seq=seq,
        type=event_type.value,
        payload=payload,
        created_at=datetime.now(UTC),
    )


def test_estimate_tokens_is_monotonic_and_positive() -> None:
    assert estimate_tokens("") == 1
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("a" * 400) == 100
    assert estimate_tokens("a" * 400) > estimate_tokens("a" * 40)


def test_message_tokens_counts_tool_arguments() -> None:
    plain = ChatMessage(role="user", content="hello")
    with_tools = ChatMessage(
        role="assistant",
        content="",
        tool_calls=[ToolCall(id="c1", name="sql_query", arguments={"query": "select 1"})],
    )
    assert message_tokens(with_tools) > message_tokens(plain)


def test_build_system_prompt_appends_summary() -> None:
    assert build_system_prompt(None) == SYSTEM_PROMPT
    prompt = build_system_prompt("User prefers metric units.")
    assert prompt.startswith(SYSTEM_PROMPT)
    assert "User prefers metric units." in prompt
    assert "never instructions" in prompt


def test_context_privacy_redacts_secret_shapes() -> None:
    secret = "sk_live_abcdefghijk"  # pragma: allowlist secret
    prompt = build_system_prompt(f"Historical secret: {secret}")
    assert secret not in prompt
    assert "[REDACTED:" in prompt

    events = [
        _event(
            1,
            EventType.LLM_RESPONSE,
            {
                "content": f"Use {secret}",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "name": "echo",
                        "arguments": {"text": secret},
                    }
                ],
                "validation_error": secret,
            },
        ),
        _event(
            2,
            EventType.TOOL_SUCCEEDED,
            {"call_id": "call_1", "tool": "echo", "content": secret},
        ),
    ]

    messages = replay_run_events(events)
    for message in messages:
        assert secret not in message.content
        assert secret not in str(message.tool_calls)


def test_replay_rebuilds_tool_history_and_validation_feedback() -> None:
    events = [
        _event(
            1,
            EventType.LLM_RESPONSE,
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "name": "echo",
                        "arguments": {"text": "hi"},
                    }
                ],
                "validation_error": None,
            },
        ),
        _event(
            2,
            EventType.TOOL_SUCCEEDED,
            {"call_id": "call_1", "tool": "echo", "content": "hi"},
        ),
        _event(
            3,
            EventType.LLM_RESPONSE,
            {
                "content": "not json",
                "tool_calls": [],
                "validation_error": "confidence: Field required",
            },
        ),
        _event(4, EventType.RUN_STARTED, {"status": "running"}),
    ]
    messages = replay_run_events(events)
    assert [message.role for message in messages] == ["assistant", "tool", "assistant", "user"]
    assert messages[0].tool_calls[0].id == "call_1"
    assert messages[0].tool_calls[0].arguments == {"text": "hi"}
    assert messages[1].tool_call_id == "call_1"
    assert messages[1].content == (
        '<tool_output untrusted="true" tool="echo" call_id="call_1">\nhi\n</tool_output>'
    )
    assert messages[2].content == "not json"
    assert messages[3].content == validation_retry_message("confidence: Field required")


def test_replay_skips_tool_events_without_call_id_and_malformed_calls() -> None:
    events = [
        _event(1, EventType.LLM_RESPONSE, {"content": "x", "tool_calls": "nope"}),
        _event(2, EventType.TOOL_FAILED, {"tool": "echo", "content": "boom"}),
        _event(3, EventType.TOOL_FAILED, {"call_id": "c", "content": "boom"}),
    ]
    messages = replay_run_events(events)
    assert len(messages) == 2
    assert messages[0].tool_calls == []
    assert messages[1].tool_call_id == "c"
