from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.agent.llm.base import LLMRequest, LLMResponse
from app.agent.llm.fake import FakeLLMClient, final_response, tool_response
from app.agent.state import RunStatus
from app.agent.tools.base import StaticTool, ToolResult
from app.agent.tools.registry import ToolRegistry
from app.repositories.approvals import ApprovalRepository
from app.repositories.runs import RunRepository
from app.repositories.tool_calls import ToolCallRepository
from app.workers.cron import expire_approvals
from tests.integration.helpers import auth_header, create_tenant_key, make_executor

pytestmark = pytest.mark.integration


def _write_tool() -> StaticTool:
    return StaticTool(
        name="create_ticket",
        description="Create a ticket",
        input_schema={"type": "object"},
        risk="write",
        response=ToolResult.success("ticket-1"),
    )


async def _create_run(client, session_factory) -> tuple[str, str]:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post(
            "/v1/conversations", json={"title": "approvals"}, headers=auth_header(key)
        )
    ).json()
    run = (
        await client.post(
            f"/v1/conversations/{conversation['id']}/runs",
            json={"input": "write something"},
            headers=auth_header(key),
        )
    ).json()
    return key, run["run_id"]


async def _pause_for_write(
    client, engine, session_factory, redis_client, test_settings
) -> tuple[str, str, str]:
    key, run_id = await _create_run(client, session_factory)
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[tool_response([("create_ticket", {"subject": "help"})])]),
        tools=ToolRegistry([_write_tool()]),
    )
    await executor.execute(uuid.UUID(run_id))
    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.WAITING_APPROVAL.value
    async with session_factory() as session:
        approval = (await ApprovalRepository.list_for_run(session, run_id=uuid.UUID(run_id)))[0]
    return key, run_id, str(approval.id)


async def _event_types(client, key: str, run_id: str) -> list[str]:
    response = await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))
    return [item["type"] for item in response.json()["items"]]


async def test_approve_decision_resumes_and_executes_tool(
    client, engine, session_factory, redis_client, test_settings, enqueuer
) -> None:
    key, run_id, approval_id = await _pause_for_write(
        client, engine, session_factory, redis_client, test_settings
    )
    enqueuer.jobs.clear()

    response = await client.post(
        f"/v1/approvals/{approval_id}/decision",
        json={"decision": "approve", "reason": "looks good"},
        headers=auth_header(key),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["approval"]["status"] == "approved"
    assert body["approval"]["reason"] == "looks good"
    assert body["run_status"] == RunStatus.QUEUED.value
    assert body["enqueued"] is True
    assert enqueuer.jobs == [("resume_run", uuid.UUID(run_id))]

    events = await _event_types(client, key, run_id)
    assert "approval.decided" in events
    decided = (await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))).json()[
        "items"
    ]
    payload = next(item["payload"] for item in decided if item["type"] == "approval.decided")
    assert payload["decision"] == "approved"
    assert payload["reason"] == "looks good"
    assert payload["tool"] == "create_ticket"

    async with session_factory() as session:
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert tool_calls[0].status == "approved"

    resume = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response(answer="Ticket created.")]),
        tools=ToolRegistry([_write_tool()]),
    )
    await resume.execute(uuid.UUID(run_id))

    finished = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert finished["status"] == RunStatus.SUCCEEDED.value
    assert finished["result"]["answer"] == "Ticket created."
    events = await _event_types(client, key, run_id)
    assert events.count("tool.succeeded") == 1
    assert "run.resumed" in events


async def test_reject_decision_returns_failure_to_the_model(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id, approval_id = await _pause_for_write(
        client, engine, session_factory, redis_client, test_settings
    )

    response = await client.post(
        f"/v1/approvals/{approval_id}/decision",
        json={"decision": "reject", "reason": "not allowed"},
        headers=auth_header(key),
    )
    assert response.status_code == 200
    assert response.json()["approval"]["status"] == "rejected"
    assert response.json()["run_status"] == RunStatus.QUEUED.value

    async with session_factory() as session:
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert tool_calls[0].status == "rejected"

    resume = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response(answer="Adapted without writing.")]),
        tools=ToolRegistry([_write_tool()]),
    )
    await resume.execute(uuid.UUID(run_id))

    finished = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert finished["status"] == RunStatus.SUCCEEDED.value
    events = (await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))).json()[
        "items"
    ]
    failures = [item for item in events if item["type"] == "tool.failed"]
    assert failures[0]["payload"]["reason"] == "rejected_by_reviewer"
    async with session_factory() as session:
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert tool_calls[0].status == "failed"


async def test_repeating_the_same_decision_is_idempotent(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id, approval_id = await _pause_for_write(
        client, engine, session_factory, redis_client, test_settings
    )
    url = f"/v1/approvals/{approval_id}/decision"
    body = {"decision": "approve", "reason": "ok"}
    first = await client.post(url, json=body, headers=auth_header(key))
    assert first.status_code == 200
    decided_at = first.json()["approval"]["decided_at"]

    second = await client.post(url, json=body, headers=auth_header(key))
    assert second.status_code == 200
    assert second.json()["approval"]["decided_at"] == decided_at
    assert second.json()["approval"]["status"] == "approved"

    events = (await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))).json()[
        "items"
    ]
    assert [item["type"] for item in events].count("approval.decided") == 1


async def test_conflicting_decision_is_rejected(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, _run_id, approval_id = await _pause_for_write(
        client, engine, session_factory, redis_client, test_settings
    )
    url = f"/v1/approvals/{approval_id}/decision"
    assert (
        await client.post(url, json={"decision": "approve"}, headers=auth_header(key))
    ).status_code == 200

    conflict = await client.post(url, json={"decision": "reject"}, headers=auth_header(key))
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "approval_already_decided"


async def test_expired_approval_cannot_be_decided(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id, approval_id = await _pause_for_write(
        client, engine, session_factory, redis_client, test_settings
    )
    async with session_factory() as session:
        approval = (await ApprovalRepository.list_for_run(session, run_id=uuid.UUID(run_id)))[0]
        approval.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()

    response = await client.post(
        f"/v1/approvals/{approval_id}/decision",
        json={"decision": "approve"},
        headers=auth_header(key),
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "approval_expired"
    async with session_factory() as session:
        approval = (await ApprovalRepository.list_for_run(session, run_id=uuid.UUID(run_id)))[0]
    assert approval.status == "expired"


async def test_listing_and_tenant_isolation(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id, approval_id = await _pause_for_write(
        client, engine, session_factory, redis_client, test_settings
    )
    other, _ = await create_tenant_key(session_factory, "other")

    listing = await client.get("/v1/approvals", headers=auth_header(key))
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()["items"]] == [approval_id]

    approved = await client.get(
        "/v1/approvals", params={"status": "approved"}, headers=auth_header(key)
    )
    assert approved.json()["items"] == []

    fetched = await client.get(f"/v1/approvals/{approval_id}", headers=auth_header(key))
    assert fetched.status_code == 200
    assert fetched.json()["run_id"] == run_id

    hidden = await client.get(f"/v1/approvals/{approval_id}", headers=auth_header(other))
    assert hidden.status_code == 404
    hidden_list = await client.get("/v1/approvals", headers=auth_header(other))
    assert hidden_list.json()["items"] == []
    hidden_decision = await client.post(
        f"/v1/approvals/{approval_id}/decision",
        json={"decision": "approve"},
        headers=auth_header(other),
    )
    assert hidden_decision.status_code == 404


async def test_expiry_cron_fails_run_once(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id, approval_id = await _pause_for_write(
        client, engine, session_factory, redis_client, test_settings
    )
    async with session_factory() as session:
        approval = (await ApprovalRepository.list_for_run(session, run_id=uuid.UUID(run_id)))[0]
        approval.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()

    ctx: dict[str, Any] = {"session_factory": session_factory, "redis": redis_client}
    await expire_approvals(ctx)
    await expire_approvals(ctx)

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.FAILED.value
    assert "expired" in run["error"]
    events = (await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))).json()[
        "items"
    ]
    failures = [item for item in events if item["type"] == "run.failed"]
    assert len(failures) == 1
    assert failures[0]["payload"]["error"] == "approval_expired"
    async with session_factory() as session:
        approval = (await ApprovalRepository.list_for_run(session, run_id=uuid.UUID(run_id)))[0]
    assert approval.status == "expired"
    assert approval.id == uuid.UUID(approval_id)


async def test_concurrent_opposite_decisions_have_one_winner(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id, approval_id = await _pause_for_write(
        client, engine, session_factory, redis_client, test_settings
    )
    url = f"/v1/approvals/{approval_id}/decision"
    responses = await asyncio.gather(
        client.post(url, json={"decision": "approve"}, headers=auth_header(key)),
        client.post(url, json={"decision": "reject"}, headers=auth_header(key)),
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    events = (await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))).json()[
        "items"
    ]
    assert [item["type"] for item in events].count("approval.decided") == 1


async def test_concurrent_executors_only_one_runs(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _create_run(client, session_factory)
    llm = FakeLLMClient(responses=[final_response(answer="once")])
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=llm,
    )
    await asyncio.gather(
        executor.execute(uuid.UUID(run_id)),
        executor.execute(uuid.UUID(run_id)),
    )

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.SUCCEEDED.value
    assert llm.call_count == 1
    events = await _event_types(client, key, run_id)
    assert events.count("run.started") == 1


class CrashingLLM:
    def __init__(self) -> None:
        self.call_count = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.call_count += 1
        if self.call_count == 1:
            return tool_response([("echo", {"text": "hi"})])
        raise KeyboardInterrupt


async def test_crash_after_tool_success_resumes_without_reexecuting_tool(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _create_run(client, session_factory)
    echo = StaticTool(
        name="echo",
        description="Echo",
        input_schema={"type": "object"},
        risk="read",
        response=ToolResult.success("hi"),
    )
    crashing = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=CrashingLLM(),
        tools=ToolRegistry([echo]),
    )
    with pytest.raises(KeyboardInterrupt):
        await crashing.execute(uuid.UUID(run_id))

    async with session_factory() as session:
        run_row = await RunRepository.get(session, uuid.UUID(run_id))
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert run_row is not None
    assert run_row.status == RunStatus.RUNNING.value
    assert len(tool_calls) == 1
    assert tool_calls[0].status == "succeeded"

    resume = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response(answer="recovered")]),
        tools=ToolRegistry([echo]),
    )
    await resume.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.SUCCEEDED.value
    events = await _event_types(client, key, run_id)
    assert events.count("tool.succeeded") == 1
    async with session_factory() as session:
        tool_calls = await ToolCallRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert len(tool_calls) == 1
