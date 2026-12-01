from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import pytest

from app.agent.llm.base import LLMRequest, LLMValidationError, ToolCall
from app.agent.llm.fake import FakeLLMClient, final_response, tool_response
from app.agent.state import RunStatus
from app.agent.tools.base import StaticTool, ToolContext, ToolResult
from app.agent.tools.registry import ToolRegistry
from app.repositories.approvals import ApprovalRepository
from app.repositories.runs import RunRepository
from app.repositories.tool_calls import ToolCallRepository
from tests.integration.helpers import auth_header, create_tenant_key, make_executor

pytestmark = pytest.mark.integration


async def _create_run(client, session_factory) -> tuple[str, str]:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post(
            "/v1/conversations", json={"title": "edge cases"}, headers=auth_header(key)
        )
    ).json()
    run = (
        await client.post(
            f"/v1/conversations/{conversation['id']}/runs",
            json={"input": "run it"},
            headers=auth_header(key),
        )
    ).json()
    return key, run["run_id"]


async def _event_types(client, key: str, run_id: str) -> list[str]:
    response = await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))
    return [item["type"] for item in response.json()["items"]]


class FailingLLM:
    async def complete(self, request: LLMRequest) -> Any:
        raise LLMValidationError("provider said no")


class SlowTool:
    name = "slow"
    description = "Sleeps"
    input_schema: ClassVar[dict[str, Any]] = {"type": "object"}
    risk = "read"

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        await asyncio.sleep(1)
        return ToolResult.success("late")


class ExplodingTool:
    name = "explode"
    description = "Raises"
    input_schema: ClassVar[dict[str, Any]] = {"type": "object"}
    risk = "read"

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        raise RuntimeError("kaboom")


class HugeTool:
    name = "huge"
    description = "Returns too much"
    input_schema: ClassVar[dict[str, Any]] = {"type": "object"}
    risk = "read"

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return ToolResult.success("x" * 1000)


def _write_tool() -> StaticTool:
    return StaticTool(
        name="write_thing",
        description="Write",
        input_schema={"type": "object"},
        risk="write",
        response=ToolResult.success("written"),
    )


async def test_llm_validation_error_fails_run(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _create_run(client, session_factory)
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FailingLLM(),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.FAILED.value
    assert "provider said no" in run["error"]
    assert (await _event_types(client, key, run_id))[-1] == "run.failed"


async def test_tool_timeout_is_returned_to_the_model(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    settings = test_settings.model_copy(update={"tool_timeout_s": 0.01})
    key, run_id = await _create_run(client, session_factory)
    executor = make_executor(
        settings=settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(
            responses=[tool_response([("slow", {})]), final_response(answer="recovered")]
        ),
        tools=ToolRegistry([SlowTool()]),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.SUCCEEDED.value
    async with session_factory() as session:
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert tool_calls[0].status == "failed"
    assert "timed out" in (tool_calls[0].error or "")


async def test_tool_exception_is_returned_to_the_model(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _create_run(client, session_factory)
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(
            responses=[tool_response([("explode", {})]), final_response(answer="adapted")]
        ),
        tools=ToolRegistry([ExplodingTool()]),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.SUCCEEDED.value
    async with session_factory() as session:
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert tool_calls[0].status == "failed"
    assert "RuntimeError: kaboom" in (tool_calls[0].error or "")


async def test_large_tool_output_is_truncated(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    settings = test_settings.model_copy(update={"max_tool_output_bytes": 100})
    _key, run_id = await _create_run(client, session_factory)
    executor = make_executor(
        settings=settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[tool_response([("huge", {})]), final_response(answer="done")]),
        tools=ToolRegistry([HugeTool()]),
    )
    await executor.execute(uuid.UUID(run_id))

    async with session_factory() as session:
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    content = tool_calls[0].result["content"]
    assert content.endswith("...[truncated]")
    assert len(content) < 200


async def test_invalid_tool_arguments_are_reported(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _create_run(client, session_factory)
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(
            responses=[
                tool_response(
                    [
                        ToolCall(
                            id="call_bad",
                            name="echo",
                            arguments=None,
                            parse_error="invalid JSON",
                        )
                    ]
                ),
                final_response(answer="recovered"),
            ]
        ),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.SUCCEEDED.value
    events = (await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))).json()
    failures = [item for item in events["items"] if item["type"] == "tool.failed"]
    assert failures[0]["payload"]["reason"] == "invalid_arguments"
    async with session_factory() as session:
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert tool_calls[0].status == "failed"


async def _pause_for_write(
    client, engine, session_factory, redis_client, test_settings
) -> tuple[str, str]:
    key, run_id = await _create_run(client, session_factory)
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(
            responses=[
                tool_response([("write_thing", {"value": 1})]),
                final_response(answer="done"),
            ]
        ),
        tools=ToolRegistry([_write_tool()]),
    )
    await executor.execute(uuid.UUID(run_id))
    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.WAITING_APPROVAL.value
    return key, run_id


async def test_rejected_approval_is_returned_to_the_model(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _pause_for_write(
        client, engine, session_factory, redis_client, test_settings
    )
    async with session_factory() as session:
        run_row = await RunRepository.get(session, uuid.UUID(run_id))
        assert run_row is not None
        approval = (await ApprovalRepository.list_for_run(session, run_id=uuid.UUID(run_id)))[0]
        await ApprovalRepository.decide(
            session,
            approval,
            approve=False,
            api_key_id=run_row.api_key_id,
            reason="not allowed",
            now=datetime.now(UTC),
        )
        run_row.status = RunStatus.QUEUED.value
        await session.commit()

    resume = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response(answer="adapted without writing")]),
        tools=ToolRegistry([_write_tool()]),
    )
    await resume.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.SUCCEEDED.value
    events = (await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))).json()
    failures = [item for item in events["items"] if item["type"] == "tool.failed"]
    assert failures[0]["payload"]["reason"] == "rejected_by_reviewer"


async def test_expired_approval_fails_run(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _pause_for_write(
        client, engine, session_factory, redis_client, test_settings
    )
    async with session_factory() as session:
        run_row = await RunRepository.get(session, uuid.UUID(run_id))
        assert run_row is not None
        run_row.status = RunStatus.QUEUED.value
        approval = (await ApprovalRepository.list_for_run(session, run_id=uuid.UUID(run_id)))[0]
        approval.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()

    resume = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response()]),
        tools=ToolRegistry([_write_tool()]),
    )
    await resume.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.FAILED.value
    assert "expired" in run["error"]
    async with session_factory() as session:
        approval = (await ApprovalRepository.list_for_run(session, run_id=uuid.UUID(run_id)))[0]
    assert approval.status == "expired"


async def test_executor_missing_run_is_noop(
    engine, session_factory, redis_client, test_settings
) -> None:
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response()]),
    )
    await executor.execute(uuid.uuid4())
