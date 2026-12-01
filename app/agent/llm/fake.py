"""Deterministic fake LLM used by tests and the offline demo.

Responses can be selected by the number of tool-result messages already in the
request. That makes the fake *resumable*: a worker restart rebuilds the same
message history and therefore picks the same next scripted response.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from app.agent.llm.base import (
    ChatMessage,
    LLMRequest,
    LLMResponse,
    ToolCall,
    Usage,
)

Selector = Callable[[LLMRequest], int]


def final_answer_content(
    answer: str = "Task complete.",
    sources: Sequence[str] | None = None,
    confidence: str = "high",
) -> str:
    return json.dumps(
        {
            "answer": answer,
            "sources": list(sources or []),
            "confidence": confidence,
        }
    )


def final_response(
    answer: str = "Task complete.",
    sources: Sequence[str] | None = None,
    confidence: str = "high",
    *,
    input_tokens: int = 10,
    output_tokens: int = 5,
) -> LLMResponse:
    return LLMResponse(
        content=final_answer_content(answer, sources, confidence),
        usage=Usage(input_tokens=input_tokens, output_tokens=output_tokens),
        model="fake-model",
        stop_reason="end_turn",
    )


def tool_response(
    calls: Sequence[tuple[str, dict[str, Any]] | ToolCall],
    *,
    content: str = "",
    input_tokens: int = 10,
    output_tokens: int = 5,
) -> LLMResponse:
    tool_calls: list[ToolCall] = []
    for item in calls:
        if isinstance(item, ToolCall):
            tool_calls.append(item)
        else:
            name, arguments = item
            tool_calls.append(
                ToolCall(id=f"call_{uuid.uuid4().hex[:10]}", name=name, arguments=arguments)
            )
    return LLMResponse(
        content=content,
        tool_calls=tool_calls,
        usage=Usage(input_tokens=input_tokens, output_tokens=output_tokens),
        model="fake-model",
        stop_reason="tool_use",
    )


def _coerce_response(value: LLMResponse | Mapping[str, Any]) -> LLMResponse:
    if isinstance(value, LLMResponse):
        return value
    calls: list[ToolCall] = []
    for index, raw in enumerate(value.get("tool_calls", [])):
        calls.append(
            ToolCall(
                id=str(raw.get("id") or f"call_{index}_{uuid.uuid4().hex[:6]}"),
                name=str(raw["name"]),
                arguments=raw.get("arguments", {}),
            )
        )
    usage_raw = value.get("usage", {})
    return LLMResponse(
        content=str(value.get("content", "")),
        tool_calls=calls,
        usage=Usage(
            input_tokens=int(usage_raw.get("input_tokens", 10)),
            output_tokens=int(usage_raw.get("output_tokens", 5)),
        ),
        model=str(value.get("model", "fake-model")),
        stop_reason=str(value.get("stop_reason", "tool_use" if calls else "end_turn")),
    )


def load_script(path: str | Path) -> dict[int, LLMResponse]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    entries: Any = raw["responses"] if isinstance(raw, dict) else raw
    script: dict[int, LLMResponse] = {}
    for entry in entries:
        index = int(entry["when_tool_results"])
        script[index] = _coerce_response(entry)
    return script


class FakeLLMClient:
    def __init__(
        self,
        responses: Sequence[LLMResponse | Mapping[str, Any]] | None = None,
        *,
        script: Mapping[int, LLMResponse | Mapping[str, Any]] | None = None,
        selector: Selector | None = None,
        default: LLMResponse | Mapping[str, Any] | None = None,
        transient_failures: int = 0,
    ) -> None:
        self._responses = [_coerce_response(item) for item in (responses or [])]
        self._script = {key: _coerce_response(value) for key, value in (script or {}).items()}
        self._selector = selector
        self._default = _coerce_response(default) if default is not None else final_response()
        self._transient_failures = transient_failures
        self.requests: list[LLMRequest] = []
        self.call_count = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        from app.agent.llm.base import LLMTransientError

        self.requests.append(request)
        self.call_count += 1
        if self.call_count <= self._transient_failures:
            raise LLMTransientError("scripted transient failure")

        if self._selector is not None:
            index = self._selector(request)
        else:
            index = sum(1 for message in request.messages if message.role == "tool")

        if self._script:
            selected = self._script.get(index)
            if selected is not None:
                return selected
            if self._responses:
                return self._next_sequential()
            return self._default
        if self._responses:
            return self._next_sequential()
        return self._default

    def _next_sequential(self) -> LLMResponse:
        if not self._responses:
            return self._default
        if len(self._responses) == 1:
            return self._responses[0]
        return self._responses.pop(0)


def last_user_message(request: LLMRequest) -> ChatMessage | None:
    for message in reversed(request.messages):
        if message.role == "user":
            return message
    return None
