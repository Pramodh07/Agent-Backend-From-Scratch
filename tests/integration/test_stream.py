from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest

from app.agent.llm.fake import FakeLLMClient, final_response
from app.core.config import Settings
from app.main import create_app
from tests.integration.helpers import auth_header, create_tenant_key, make_executor

pytestmark = pytest.mark.integration


async def _queued_run(client, session_factory) -> tuple[str, str]:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post("/v1/conversations", json={"title": "stream"}, headers=auth_header(key))
    ).json()
    run = (
        await client.post(
            f"/v1/conversations/{conversation['id']}/runs",
            json={"input": "finish"},
            headers=auth_header(key),
        )
    ).json()
    return key, run["run_id"]


async def _succeeded_run(
    client, engine, session_factory, redis_client, test_settings
) -> tuple[str, str]:
    key, run_id = await _queued_run(client, session_factory)
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response(answer="done")]),
    )
    await executor.execute(uuid.UUID(run_id))
    return key, run_id


async def _body(response: httpx.Response) -> str:
    return "".join([chunk async for chunk in response.aiter_text()])


async def _consume_stream(client, run_id: str, key: str) -> str:
    async with client.stream(
        "GET", f"/v1/runs/{run_id}/stream", headers=auth_header(key)
    ) as response:
        assert response.status_code == 200
        return await _body(response)


async def test_stream_replays_all_events_and_closes(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _succeeded_run(client, engine, session_factory, redis_client, test_settings)
    async with client.stream(
        "GET", f"/v1/runs/{run_id}/stream", headers=auth_header(key)
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        body = await _body(response)

    assert body.index("event: run.queued") < body.index("event: run.succeeded")
    assert "id: 1\n" in body
    assert "id: 5\n" in body
    assert "event: run.succeeded" in body


async def test_stream_replays_after_last_event_id(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _succeeded_run(client, engine, session_factory, redis_client, test_settings)
    headers = {**auth_header(key), "Last-Event-ID": "3"}
    async with client.stream("GET", f"/v1/runs/{run_id}/stream", headers=headers) as response:
        assert response.status_code == 200
        body = await _body(response)

    assert "id: 1\n" not in body
    assert "id: 3\n" not in body
    assert "id: 4\n" in body
    assert "id: 5\n" in body


async def test_stream_delivers_live_events_until_terminal(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _queued_run(client, session_factory)
    channel = f"run:{run_id}"
    consumer = asyncio.create_task(_consume_stream(client, run_id, key))

    for _ in range(250):
        counts = await redis_client.pubsub_numsub(channel)
        if counts and counts[0][1] >= 1:
            break
        await asyncio.sleep(0.02)
    else:
        consumer.cancel()
        pytest.fail("stream never subscribed to redis")

    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=FakeLLMClient(responses=[final_response(answer="live")]),
    )
    await executor.execute(uuid.UUID(run_id))
    body = await asyncio.wait_for(consumer, timeout=10)

    assert body.index("event: run.queued") < body.index("event: llm.request")
    assert body.index("event: llm.request") < body.index("event: run.succeeded")
    assert body.count("event: run.succeeded") == 1


async def test_stream_requires_auth_and_ownership(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _succeeded_run(client, engine, session_factory, redis_client, test_settings)
    other, _ = await create_tenant_key(session_factory, "other")

    unauth = await client.get(f"/v1/runs/{run_id}/stream")
    assert unauth.status_code == 401

    query = await client.get(f"/v1/runs/{run_id}/stream", params={"api_key": key})
    assert query.status_code == 401

    hidden = await client.get(f"/v1/runs/{run_id}/stream", headers=auth_header(other))
    assert hidden.status_code == 404


async def test_stream_rejects_invalid_last_event_id(
    client, engine, session_factory, redis_client, test_settings
) -> None:
    key, run_id = await _succeeded_run(client, engine, session_factory, redis_client, test_settings)
    headers = {**auth_header(key), "Last-Event-ID": "not-a-number"}
    response = await client.get(f"/v1/runs/{run_id}/stream", headers=headers)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"


async def test_stream_query_auth_when_explicitly_enabled(
    client, engine, session_factory, redis_client, test_settings, enqueuer
) -> None:
    enabled = test_settings.model_copy(update={"sse_allow_query_auth": True})
    key, run_id = await _succeeded_run(
        client=client,
        engine=engine,
        session_factory=session_factory,
        redis_client=redis_client,
        test_settings=enabled,
    )
    app = create_app(
        enabled,
        session_factory=session_factory,
        redis_client=redis_client,
        enqueuer=enqueuer,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
            async with http_client.stream(
                "GET",
                f"/v1/runs/{run_id}/stream",
                params={"api_key": key},
            ) as response:
                assert response.status_code == 200
                body = await _body(response)
    assert "run.succeeded" in body


async def test_stream_query_auth_setting_defaults_off(test_settings: Settings) -> None:
    assert test_settings.sse_allow_query_auth is False
