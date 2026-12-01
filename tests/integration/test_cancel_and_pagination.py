from __future__ import annotations

import uuid

import pytest

from app.agent.llm.fake import FakeLLMClient, final_response, tool_response
from app.agent.state import RunStatus
from app.agent.tools.base import StaticTool, ToolResult
from app.agent.tools.registry import ToolRegistry
from app.repositories.approvals import ApprovalRepository
from app.repositories.conversations import ConversationRepository
from tests.integration.helpers import auth_header, create_tenant_key, make_executor

pytestmark = pytest.mark.integration


async def _tenant_and_conversation(client, session_factory, title: str) -> tuple[str, str]:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post("/v1/conversations", json={"title": title}, headers=auth_header(key))
    ).json()
    return key, conversation["id"]


async def _pause_for_write(client, engine, session_factory, redis_client, test_settings):
    key, conversation_id = await _tenant_and_conversation(client, session_factory, "cancel waiting")
    run = (
        await client.post(
            f"/v1/conversations/{conversation_id}/runs",
            json={"input": "write something"},
            headers=auth_header(key),
        )
    ).json()
    write_tool = StaticTool(
        name="create_ticket",
        description="Create",
        input_schema={"type": "object"},
        risk="write",
        response=ToolResult.success("ticket"),
    )
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[tool_response([("create_ticket", {})])]),
        tools=ToolRegistry([write_tool]),
    )
    await executor.execute(uuid.UUID(run["run_id"]))
    status = await client.get(f"/v1/runs/{run['run_id']}", headers=auth_header(key))
    assert status.json()["status"] == RunStatus.WAITING_APPROVAL.value
    return key, run["run_id"]


async def test_cancel_waiting_approval_expires_approval(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _pause_for_write(
        client, engine, session_factory, redis_client, test_settings
    )

    cancelled = await client.post(f"/v1/runs/{run_id}/cancel", headers=auth_header(key))
    assert cancelled.status_code == 200
    body = cancelled.json()
    assert body["status"] == RunStatus.CANCELLED.value
    assert body["cancel_requested"] is True

    async with session_factory() as session:
        approvals = await ApprovalRepository.list_for_run(session, run_id=uuid.UUID(run_id))
    assert approvals[0].status == "expired"

    events = (await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))).json()[
        "items"
    ]
    assert [item["type"] for item in events].count("run.cancelled") == 1

    again = await client.post(f"/v1/runs/{run_id}/cancel", headers=auth_header(key))
    assert again.status_code == 200
    events_again = (await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))).json()[
        "items"
    ]
    assert len(events_again) == len(events)


async def test_cancel_terminal_run_is_a_noop(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, conversation_id = await _tenant_and_conversation(
        client, session_factory, "cancel terminal"
    )
    run = (
        await client.post(
            f"/v1/conversations/{conversation_id}/runs",
            json={"input": "finish quickly"},
            headers=auth_header(key),
        )
    ).json()
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response(answer="done")]),
    )
    await executor.execute(uuid.UUID(run["run_id"]))

    events_before = (
        await client.get(f"/v1/runs/{run['run_id']}/events", headers=auth_header(key))
    ).json()["items"]
    response = await client.post(f"/v1/runs/{run['run_id']}/cancel", headers=auth_header(key))
    assert response.status_code == 200
    assert response.json()["status"] == RunStatus.SUCCEEDED.value
    assert response.json()["cancel_requested"] is False
    events_after = (
        await client.get(f"/v1/runs/{run['run_id']}/events", headers=auth_header(key))
    ).json()["items"]
    assert len(events_after) == len(events_before)


async def test_message_pagination(client, session_factory) -> None:
    key, conversation_id = await _tenant_and_conversation(client, session_factory, "messages")
    async with session_factory() as session:
        for index in range(3):
            await ConversationRepository.add_message(
                session,
                conversation_id=uuid.UUID(conversation_id),
                role="user",
                content=f"message {index}",
            )
        await session.commit()

    first = await client.get(
        f"/v1/conversations/{conversation_id}",
        params={"limit": 2},
        headers=auth_header(key),
    )
    body = first.json()
    assert len(body["messages"]) == 2
    assert body["next_cursor"]

    second = await client.get(
        f"/v1/conversations/{conversation_id}",
        params={"limit": 2, "cursor": body["next_cursor"]},
        headers=auth_header(key),
    )
    second_body = second.json()
    assert len(second_body["messages"]) == 1
    assert second_body["next_cursor"] is None

    seen = [item["content"] for item in body["messages"]] + [
        item["content"] for item in second_body["messages"]
    ]
    assert sorted(seen) == ["message 0", "message 1", "message 2"]

    invalid = await client.get(
        f"/v1/conversations/{conversation_id}",
        params={"cursor": "not-a-cursor"},
        headers=auth_header(key),
    )
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "invalid_cursor"
