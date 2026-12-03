from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, ClassVar

import httpx
import pytest

from app.agent.llm.fake import FakeLLMClient, final_response, tool_response
from app.agent.state import RunStatus
from app.agent.tools.base import ToolContext, ToolResult
from app.agent.tools.registry import ToolRegistry
from app.demo import iter_sse_events
from app.main import create_app
from tests.integration.helpers import auth_header, create_tenant_key, make_executor

pytestmark = pytest.mark.integration


class EchoTool:
    name = "echo"
    description = "Echo a short string"
    input_schema: ClassVar[dict[str, Any]] = {"type": "object"}
    risk = "read"

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return ToolResult.success(str(arguments.get("text") or "ok"))


class WriteEchoTool:
    name = "write_echo"
    description = "Write a short string (requires approval)"
    input_schema: ClassVar[dict[str, Any]] = {"type": "object"}
    risk = "write"

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return ToolResult.success(f"wrote {arguments.get('text')}")


class InlineEnqueuer:
    """Run jobs in the current event loop instead of through ARQ."""

    def __init__(self, executor: Any) -> None:
        self._executor = executor
        self._tasks: list[asyncio.Task[None]] = []

    async def enqueue(self, function: str, run_id: uuid.UUID) -> None:
        self._tasks.append(asyncio.create_task(self._executor.execute(run_id)))

    async def close(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks)


async def _wait_for_status(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    run_id: str,
    statuses: set[str],
    *,
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = (await client.get(f"/v1/runs/{run_id}", headers=headers)).json()
        if last.get("status") in statuses:
            return last
        await asyncio.sleep(0.05)
    raise AssertionError(f"run did not reach {statuses}; last status {last.get('status')}")


async def test_full_http_flow_pauses_for_approval_and_finishes(
    test_settings,
    engine,
    session_factory,
    redis_client,
) -> None:
    llm = FakeLLMClient(
        responses=[
            tool_response([("echo", {"text": "hello"})]),
            tool_response([("write_echo", {"text": "ticket"})]),
            final_response(answer="all done", sources=["https://example.com"]),
        ]
    )
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=llm,
        tools=ToolRegistry([EchoTool(), WriteEchoTool()]),
    )
    enqueuer = InlineEnqueuer(executor)
    app = create_app(
        test_settings,
        session_factory=session_factory,
        redis_client=redis_client,
        enqueuer=enqueuer,
    )
    key, _ = await create_tenant_key(session_factory)
    headers = auth_header(key)

    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test", timeout=20.0
            ) as client:
                conversation = (
                    await client.post(
                        "/v1/conversations",
                        json={"title": "e2e"},
                        headers=headers,
                    )
                ).json()
                created = (
                    await client.post(
                        f"/v1/conversations/{conversation['id']}/runs",
                        json={"input": "run the full flow"},
                        headers={**headers, "Idempotency-Key": f"e2e-{uuid.uuid4().hex}"},
                    )
                ).json()
                run_id = str(created["run_id"])

                waiting = await _wait_for_status(
                    client, headers, run_id, {RunStatus.WAITING_APPROVAL.value}
                )
                assert waiting["status"] == RunStatus.WAITING_APPROVAL.value

                approvals = (await client.get("/v1/approvals", headers=headers)).json()["items"]
                assert len(approvals) == 1
                approval_id = approvals[0]["id"]
                assert approvals[0]["status"] == "pending"

                decision = await client.post(
                    f"/v1/approvals/{approval_id}/decision",
                    json={"decision": "approve", "reason": "e2e"},
                    headers=headers,
                )
                assert decision.status_code == 200
                assert decision.json()["enqueued"] is True

                final = await _wait_for_status(client, headers, run_id, {RunStatus.SUCCEEDED.value})
                assert final["status"] == RunStatus.SUCCEEDED.value
                assert final["result"]["answer"] == "all done"
                assert final["tokens_in"] > 0
                assert final["tokens_out"] > 0

                events = (
                    await client.get(f"/v1/runs/{run_id}/events?limit=500", headers=headers)
                ).json()["items"]
                types = [event["type"] for event in events]
                assert types[0] == "run.queued"
                assert types[-1] == "run.succeeded"
                assert types.count("tool.succeeded") == 2
                assert "approval.required" in types
                assert "approval.decided" in types
                write_succeeded = [
                    event
                    for event in events
                    if event["type"] == "tool.succeeded"
                    and event["payload"].get("tool") == "write_echo"
                ]
                assert write_succeeded
                assert write_succeeded[0]["payload"]["content"] == "wrote ticket"

                # A terminal run replays the full durable log and closes.
                async with client.stream(
                    "GET",
                    f"/v1/runs/{run_id}/stream",
                    headers={**headers, "Accept": "text/event-stream"},
                ) as response:
                    assert response.status_code == 200
                    assert response.headers["content-type"].startswith("text/event-stream")
                    streamed = [event async for event in iter_sse_events(response)]

                assert [event["seq"] for event in streamed] == [event["seq"] for event in events]
                assert streamed[-1]["type"] == "run.succeeded"
    finally:
        await enqueuer.close()
