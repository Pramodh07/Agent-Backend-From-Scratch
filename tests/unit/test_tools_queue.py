from __future__ import annotations

import uuid

import pytest

from app.agent.tools.base import (
    StaticTool,
    ToolContext,
    ToolResult,
    canonical_json,
    tool_call_key,
)
from app.agent.tools.registry import ToolRegistry
from app.services import queue as queue_module
from app.services.queue import ArqEnqueuer


def test_tool_registry_operations() -> None:
    first = StaticTool(name="a", description="A", input_schema={"type": "object"})
    second = StaticTool(name="b", description="B", input_schema={"type": "object"})
    registry = ToolRegistry([first, second])

    assert len(registry) == 2
    assert registry.names() == ["a", "b"]
    assert "a" in registry
    assert "missing" not in registry
    assert registry.get("b") is second
    assert [spec.name for spec in registry.specs()] == ["a", "b"]

    with pytest.raises(ValueError):
        registry.register(first)


def test_tool_result_helpers_and_canonical_json() -> None:
    success = ToolResult.success("ok", {"rows": 1})
    failure = ToolResult.failure("boom")
    assert success.ok and success.content == "ok" and success.data == {"rows": 1}
    assert not failure.ok and failure.content == "boom"
    assert canonical_json({"b": 2, "a": 1}) == '{"a":1,"b":2}'
    assert canonical_json({"x": object()}).startswith('{"x":"<object object at')


def test_tool_call_key_is_stable_and_argument_sensitive() -> None:
    run_id = uuid.uuid4()
    base = tool_call_key(run_id, 1, "echo", {"text": "hi"})
    assert base == tool_call_key(run_id, 1, "echo", {"text": "hi"})
    assert base != tool_call_key(run_id, 2, "echo", {"text": "hi"})
    assert base != tool_call_key(run_id, 1, "other", {"text": "hi"})
    assert base != tool_call_key(run_id, 1, "echo", {"text": "bye"})
    assert len(base) == 64


async def test_static_tool_returns_configured_result() -> None:
    tool = StaticTool(
        name="echo",
        description="Echo",
        input_schema={"type": "object"},
        response=ToolResult.success("fixed"),
    )
    context = ToolContext(
        run_id=uuid.uuid4(),
        tool_call_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        api_key_id=uuid.uuid4(),
        step_index=0,
        llm_call_id="call_1",
    )
    result = await tool.run({"anything": True}, context)
    assert result.content == "fixed"


class FakePool:
    def __init__(self) -> None:
        self.jobs: list[tuple[object, ...]] = []
        self.closed = False

    async def enqueue_job(self, *args: object) -> None:
        self.jobs.append(args)

    async def aclose(self) -> None:
        self.closed = True


async def test_arq_enqueuer_reuses_pool_and_closes(monkeypatch) -> None:
    pool = FakePool()
    calls = {"count": 0}

    async def fake_create_pool(settings: object) -> FakePool:
        calls["count"] += 1
        return pool

    monkeypatch.setattr(queue_module, "create_pool", fake_create_pool)
    enqueuer = ArqEnqueuer("redis://localhost:6379/0")
    first = uuid.uuid4()
    second = uuid.uuid4()
    await enqueuer.enqueue("execute_run", first)
    await enqueuer.enqueue("resume_run", second)

    assert calls["count"] == 1
    assert pool.jobs == [("execute_run", str(first)), ("resume_run", str(second))]

    await enqueuer.close()
    assert pool.closed
    await enqueuer.close()
