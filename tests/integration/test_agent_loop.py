from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.agent.context import summarize_conversation
from app.agent.limits import advisory_lock, lock_key
from app.agent.llm.base import LLMResponse, Usage
from app.agent.llm.fake import FakeLLMClient, final_response, tool_response
from app.agent.state import RunStatus
from app.agent.tools.base import StaticTool, ToolResult
from app.agent.tools.registry import ToolRegistry
from app.core.config import Settings
from app.db.models.conversation import Conversation
from app.repositories.approvals import ApprovalRepository
from app.repositories.conversations import ConversationRepository
from app.repositories.runs import RunRepository
from app.repositories.tool_calls import ToolCallRepository
from tests.integration.helpers import auth_header, create_tenant_key, make_executor

pytestmark = pytest.mark.integration


async def _create_run(
    client,
    session_factory,
    *,
    input_text: str = "Do the task",
    max_steps: int | None = None,
    token_budget: int | None = None,
) -> tuple[str, str, str]:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post(
            "/v1/conversations", json={"title": "agent loop"}, headers=auth_header(key)
        )
    ).json()
    body: dict[str, object] = {"input": input_text}
    if max_steps is not None:
        body["max_steps"] = max_steps
    if token_budget is not None:
        body["token_budget"] = token_budget
    run = (
        await client.post(
            f"/v1/conversations/{conversation['id']}/runs",
            json=body,
            headers=auth_header(key),
        )
    ).json()
    return key, conversation["id"], run["run_id"]


def _echo_tool() -> StaticTool:
    return StaticTool(
        name="echo",
        description="Return fixed text",
        input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
        risk="read",
        response=ToolResult.success("hi"),
    )


async def _event_types(client, key: str, run_id: str) -> list[str]:
    response = await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))
    assert response.status_code == 200
    return [item["type"] for item in response.json()["items"]]


async def test_happy_path_run_succeeds_and_persists_messages(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, conversation_id, run_id = await _create_run(client, session_factory)
    llm = FakeLLMClient(
        responses=[final_response(answer="Completed the task.", sources=["memory"])]
    )
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=llm,
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.SUCCEEDED.value
    assert run["result"] == {
        "answer": "Completed the task.",
        "sources": ["memory"],
        "confidence": "high",
    }
    assert run["tokens_in"] == 10
    assert run["tokens_out"] == 5
    assert run["cost_usd"] == 0.0
    assert run["started_at"] is not None
    assert run["finished_at"] is not None

    assert await _event_types(client, key, run_id) == [
        "run.queued",
        "run.started",
        "llm.request",
        "llm.response",
        "run.succeeded",
    ]

    detail = (
        await client.get(f"/v1/conversations/{conversation_id}", headers=auth_header(key))
    ).json()
    assert [message["role"] for message in detail["messages"]] == ["user", "assistant"]
    assert detail["messages"][1]["content"] == "Completed the task."

    assert len(llm.requests) == 1
    assert llm.requests[0].model == "fake-model"
    assert "careful tool-using agent" in llm.requests[0].system


async def test_multi_step_tool_run(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, _conversation_id, run_id = await _create_run(client, session_factory)
    llm = FakeLLMClient(
        responses=[
            tool_response([("echo", {"text": "hello"})]),
            final_response(answer="Echoed hello.", sources=["echo"]),
        ]
    )
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=llm,
        tools=ToolRegistry([_echo_tool()]),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.SUCCEEDED.value
    assert run["tokens_in"] == 20
    assert run["tokens_out"] == 10

    assert await _event_types(client, key, run_id) == [
        "run.queued",
        "run.started",
        "llm.request",
        "llm.response",
        "tool.requested",
        "tool.started",
        "tool.succeeded",
        "llm.request",
        "llm.response",
        "run.succeeded",
    ]

    async with session_factory() as session:
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert len(tool_calls) == 1
    assert tool_calls[0].tool_name == "echo"
    assert tool_calls[0].status == "succeeded"
    assert tool_calls[0].result == {"content": "hi", "data": None}
    assert tool_calls[0].duration_ms is not None

    assert len(llm.requests) == 2
    replayed = llm.requests[1].messages
    assert replayed[-2].role == "assistant"
    assert replayed[-2].tool_calls[0].name == "echo"
    assert replayed[-1].role == "tool"
    assert replayed[-1].content.startswith('<tool_output untrusted="true" tool="echo"')
    assert "\nhi\n" in replayed[-1].content


async def test_second_execution_is_idempotent(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, _conversation_id, run_id = await _create_run(client, session_factory)
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response()]),
    )
    await executor.execute(uuid.UUID(run_id))
    before = await _event_types(client, key, run_id)
    await executor.execute(uuid.UUID(run_id))
    after = await _event_types(client, key, run_id)
    assert before == after


async def test_max_steps_fails_run(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, _conversation_id, run_id = await _create_run(client, session_factory, max_steps=1)
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(
            responses=[
                tool_response([("echo", {"text": "hi"})]),
                final_response(answer="too late"),
            ]
        ),
        tools=ToolRegistry([_echo_tool()]),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.FAILED.value
    assert "maximum of 1" in run["error"]
    events = await _event_types(client, key, run_id)
    assert events[-1] == "run.failed"
    assert "tool.succeeded" in events


async def test_token_budget_fails_run(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, _conversation_id, run_id = await _create_run(client, session_factory, token_budget=1)
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response()]),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.FAILED.value
    assert "token budget" in run["error"]
    assert (await _event_types(client, key, run_id))[-1] == "run.failed"


async def test_final_answer_validation_retry_then_success(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, _conversation_id, run_id = await _create_run(client, session_factory)
    llm = FakeLLMClient(
        responses=[
            LLMResponse(content="not json", usage=Usage(input_tokens=1, output_tokens=1)),
            final_response(answer="fixed"),
        ]
    )
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=llm,
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.SUCCEEDED.value
    events = (await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))).json()
    responses = [item for item in events["items"] if item["type"] == "llm.response"]
    assert len(responses) == 2
    assert responses[0]["payload"]["validation_error"]
    assert responses[1]["payload"]["validation_error"] is None
    assert [item["type"] for item in events["items"]].count("llm.request") == 2

    second_request = llm.requests[1]
    assert second_request.messages[-2].content == "not json"
    assert second_request.messages[-1].role == "user"
    assert "not a valid final answer" in second_request.messages[-1].content


async def test_final_answer_retries_exhausted(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    strict = test_settings.model_copy(update={"final_answer_retries": 0})
    key, _conversation_id, run_id = await _create_run(client, session_factory)
    executor = make_executor(
        settings=strict,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[LLMResponse(content="still not json")]),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.FAILED.value
    assert "valid final answer" in run["error"]


async def test_transient_llm_errors_are_retried(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, _conversation_id, run_id = await _create_run(client, session_factory)
    llm = FakeLLMClient(transient_failures=1, default=final_response(answer="after retry"))
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=llm,
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.SUCCEEDED.value
    assert run["result"]["answer"] == "after retry"
    assert llm.call_count == 2


async def test_unknown_tool_limit_fails_run(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    strict = test_settings.model_copy(update={"unknown_tool_error_limit": 0})
    key, _conversation_id, run_id = await _create_run(client, session_factory)
    executor = make_executor(
        settings=strict,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[tool_response([("ghost", {})])]),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.FAILED.value
    assert "tools that do not exist" in run["error"]
    async with session_factory() as session:
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert tool_calls[0].status == "failed"
    assert tool_calls[0].error == "Unknown tool: ghost"


async def test_write_tool_pauses_then_resumes_after_approval(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, _conversation_id, run_id = await _create_run(client, session_factory)
    write_tool = StaticTool(
        name="create_ticket",
        description="Create a ticket",
        input_schema={"type": "object"},
        risk="write",
        response=ToolResult.success("ticket-1"),
    )
    llm = FakeLLMClient(
        responses=[
            tool_response([("create_ticket", {"subject": "help"})]),
            final_response(answer="Ticket created."),
        ]
    )
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=llm,
        tools=ToolRegistry([write_tool]),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.WAITING_APPROVAL.value
    events = await _event_types(client, key, run_id)
    assert events[-2:] == ["approval.required", "run.waiting_approval"]
    async with session_factory() as session:
        approvals = await ApprovalRepository.list_for_run(session, run_id=uuid.UUID(run_id))
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert len(approvals) == 1
    assert approvals[0].status == "pending"
    assert tool_calls[0].status == "awaiting_approval"

    await executor.execute(uuid.UUID(run_id))
    still_waiting = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert still_waiting["status"] == RunStatus.WAITING_APPROVAL.value
    assert llm.call_count == 1

    async with session_factory() as session:
        run_row = await RunRepository.get(session, uuid.UUID(run_id))
        assert run_row is not None
        approval = (await ApprovalRepository.list_for_run(session, run_id=uuid.UUID(run_id)))[0]
        await ApprovalRepository.decide(
            session,
            approval,
            approve=True,
            api_key_id=run_row.api_key_id,
            reason="looks good",
            now=datetime.now(UTC),
        )
        run_row.status = RunStatus.QUEUED.value
        await session.commit()

    resume_executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response(answer="Ticket created.")]),
        tools=ToolRegistry([write_tool]),
    )
    await resume_executor.execute(uuid.UUID(run_id))

    finished = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert finished["status"] == RunStatus.SUCCEEDED.value
    assert finished["result"]["answer"] == "Ticket created."
    events = await _event_types(client, key, run_id)
    assert "run.resumed" in events
    assert "tool.succeeded" in events


async def test_cancel_requested_is_honoured_before_llm_call(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, _conversation_id, run_id = await _create_run(client, session_factory)
    async with session_factory() as session:
        run_row = await RunRepository.get(session, uuid.UUID(run_id))
        assert run_row is not None
        run_row.cancel_requested = True
        await session.commit()

    llm = FakeLLMClient(responses=[final_response()])
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=llm,
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.CANCELLED.value
    assert llm.call_count == 0
    assert (await _event_types(client, key, run_id))[-1] == "run.cancelled"


async def test_wall_clock_timeout_fails_run(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, _conversation_id, run_id = await _create_run(client, session_factory)
    async with session_factory() as session:
        run_row = await RunRepository.get(session, uuid.UUID(run_id))
        assert run_row is not None
        run_row.started_at = datetime.now(UTC) - timedelta(seconds=10_000)
        await session.commit()

    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response()]),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.FAILED.value
    assert "wall-clock" in run["error"]


async def test_advisory_lock_makes_duplicate_executor_a_noop(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, _conversation_id, run_id = await _create_run(client, session_factory)
    llm = FakeLLMClient(responses=[final_response()])
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=llm,
    )
    async with advisory_lock(engine, lock_key(uuid.UUID(run_id))) as acquired:
        assert acquired
        await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.QUEUED.value
    assert llm.call_count == 0
    assert await _event_types(client, key, run_id) == ["run.queued"]


async def test_summarize_conversation_updates_summary(
    client, session_factory, test_settings
) -> None:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post("/v1/conversations", json={"title": "summary"}, headers=auth_header(key))
    ).json()
    async with session_factory() as session:
        conversation_row = await session.get(Conversation, uuid.UUID(conversation["id"]))
        assert conversation_row is not None
        for index in range(4):
            await ConversationRepository.add_message(
                session,
                conversation_id=conversation_row.id,
                role="user",
                content=f"message {index} " + ("detail " * 50),
            )
        await session.commit()

        short_settings = test_settings.model_copy(update={"summary_threshold_tokens": 10})
        llm = FakeLLMClient(default=LLMResponse(content="Durable summary"))
        summary = await summarize_conversation(
            session, conversation=conversation_row, llm=llm, settings=short_settings
        )
        await session.commit()
        await session.refresh(conversation_row)

    assert summary == "Durable summary"
    assert conversation_row.summary == "Durable summary"
    assert llm.call_count == 1

    async with session_factory() as session:
        conversation_row = await session.get(Conversation, uuid.UUID(conversation["id"]))
        assert conversation_row is not None
        llm = FakeLLMClient(default=LLMResponse(content="should not be used"))
        assert (
            await summarize_conversation(
                session,
                conversation=conversation_row,
                llm=llm,
                settings=Settings(
                    _env_file=None,
                    database_url=test_settings.database_url,
                    sample_database_url=test_settings.sample_database_url,
                    redis_url=test_settings.redis_url,
                    internal_service_token="test-internal-token",
                    otel_exporter="none",
                ),
            )
            is None
        )
        assert llm.call_count == 0
