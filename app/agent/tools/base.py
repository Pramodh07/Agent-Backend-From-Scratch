"""Tool contract shared by the agent loop and every tool implementation."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

Risk = Literal["read", "write"]


@dataclass(slots=True)
class ToolContext:
    """Execution identity passed to a tool.

    A tool never sees API keys or raw credentials; it only gets identifiers it
    may use for audit and policy decisions.
    """

    run_id: uuid.UUID
    tool_call_id: uuid.UUID
    conversation_id: uuid.UUID
    api_key_id: uuid.UUID
    step_index: int
    llm_call_id: str


@dataclass(slots=True)
class ToolResult:
    content: str
    data: Any = None
    ok: bool = True

    @classmethod
    def success(cls, content: str, data: Any = None) -> ToolResult:
        return cls(content=content, data=data, ok=True)

    @classmethod
    def failure(cls, content: str) -> ToolResult:
        return cls(content=content, data=None, ok=False)


class ToolExecutionError(Exception):
    """A tool failed in a way that should be reported back to the model."""


@runtime_checkable
class Tool(Protocol):
    name: str
    description: str
    input_schema: dict[str, Any]
    risk: Risk

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult: ...


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def tool_call_key(
    run_id: uuid.UUID,
    step_index: int,
    tool_name: str,
    arguments: dict[str, Any] | None,
) -> str:
    """Stable identity for a tool call across worker crashes and redelivery."""

    material = f"{run_id}|{step_index}|{tool_name}|{canonical_json(arguments or {})}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class StaticTool:
    """Small helper for tests and deterministic tools.

    Production tools normally subclass or implement :class:`Tool` directly;
    this keeps fake tools declarative without adding framework machinery.
    """

    name: str
    description: str
    input_schema: dict[str, Any]
    risk: Risk = "read"
    response: ToolResult = field(default_factory=lambda: ToolResult.success("ok"))

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return self.response
