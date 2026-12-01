from __future__ import annotations

import uuid

import pytest

from tests.integration.helpers import auth_header, create_tenant_key

pytestmark = pytest.mark.integration


async def test_conversation_lifecycle_and_tenant_isolation(client, session_factory) -> None:
    key, _ = await create_tenant_key(session_factory, "alice")
    other, _ = await create_tenant_key(session_factory, "bob")

    created = await client.post(
        "/v1/conversations", json={"title": "Support triage"}, headers=auth_header(key)
    )
    assert created.status_code == 201
    conversation = created.json()
    conversation_id = conversation["id"]
    assert conversation["title"] == "Support triage"
    assert conversation["summary"] is None

    listing = await client.get("/v1/conversations", headers=auth_header(key))
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()["items"]] == [conversation_id]

    detail = await client.get(f"/v1/conversations/{conversation_id}", headers=auth_header(key))
    assert detail.status_code == 200
    assert detail.json()["messages"] == []

    hidden = await client.get(f"/v1/conversations/{conversation_id}", headers=auth_header(other))
    assert hidden.status_code == 404
    assert hidden.json()["error"]["code"] == "not_found"

    invalid_cursor = await client.get(
        "/v1/conversations", params={"cursor": "bogus"}, headers=auth_header(key)
    )
    assert invalid_cursor.status_code == 400
    assert invalid_cursor.json()["error"]["code"] == "invalid_cursor"


async def test_conversation_pagination(client, session_factory) -> None:
    key, _ = await create_tenant_key(session_factory)
    ids = []
    for index in range(3):
        response = await client.post(
            "/v1/conversations", json={"title": f"c{index}"}, headers=auth_header(key)
        )
        ids.append(response.json()["id"])

    first = await client.get("/v1/conversations", params={"limit": 2}, headers=auth_header(key))
    body = first.json()
    assert [item["id"] for item in body["items"]] == list(reversed(ids))[:2]
    assert body["next_cursor"]

    second = await client.get(
        "/v1/conversations",
        params={"limit": 2, "cursor": body["next_cursor"]},
        headers=auth_header(key),
    )
    second_body = second.json()
    assert [item["id"] for item in second_body["items"]] == [ids[0]]
    assert second_body["next_cursor"] is None


async def test_create_run_persists_message_and_event(client, session_factory, enqueuer) -> None:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post("/v1/conversations", json={"title": "runs"}, headers=auth_header(key))
    ).json()

    response = await client.post(
        f"/v1/conversations/{conversation['id']}/runs",
        json={"input": "  Find the top customers  "},
        headers=auth_header(key),
    )
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued"
    run_id = body["run_id"]
    assert enqueuer.jobs == [("execute_run", uuid.UUID(run_id))]

    run = await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))
    assert run.status_code == 200
    run_body = run.json()
    assert run_body["input"] == "Find the top customers"
    assert run_body["model"] == "fake-model"
    assert run_body["max_steps"] == 10
    assert run_body["tokens_in"] == 0
    assert run_body["cost_usd"] == 0.0

    events = await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(key))
    assert events.status_code == 200
    items = events.json()["items"]
    assert [event["seq"] for event in items] == [1]
    assert items[0]["type"] == "run.queued"

    detail = await client.get(f"/v1/conversations/{conversation['id']}", headers=auth_header(key))
    messages = detail.json()["messages"]
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    assert messages[0]["content"] == "Find the top customers"


async def test_idempotency_key_replays_original_run(client, session_factory, enqueuer) -> None:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post("/v1/conversations", json={"title": "idem"}, headers=auth_header(key))
    ).json()
    url = f"/v1/conversations/{conversation['id']}/runs"
    headers = {**auth_header(key), "Idempotency-Key": "abc-123"}
    body = {"input": "same task", "max_steps": 4}

    first = await client.post(url, json=body, headers=headers)
    second = await client.post(url, json=body, headers=headers)
    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["run_id"] == second.json()["run_id"]
    assert len(enqueuer.jobs) == 1

    conflict = await client.post(url, json={"input": "different"}, headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"

    detail = await client.get(f"/v1/conversations/{conversation['id']}", headers=auth_header(key))
    assert len(detail.json()["messages"]) == 1


async def test_without_idempotency_key_creates_distinct_runs(
    client, session_factory, enqueuer
) -> None:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post("/v1/conversations", json={"title": "no-idem"}, headers=auth_header(key))
    ).json()
    url = f"/v1/conversations/{conversation['id']}/runs"
    first = await client.post(url, json={"input": "hello"}, headers=auth_header(key))
    second = await client.post(url, json={"input": "hello"}, headers=auth_header(key))
    assert first.json()["run_id"] != second.json()["run_id"]
    assert len(enqueuer.jobs) == 2


async def test_run_validation_and_tenant_isolation(client, session_factory) -> None:
    key, _ = await create_tenant_key(session_factory, "owner")
    other, _ = await create_tenant_key(session_factory, "other")
    conversation = (
        await client.post("/v1/conversations", json={"title": "limits"}, headers=auth_header(key))
    ).json()
    url = f"/v1/conversations/{conversation['id']}/runs"

    too_many_steps = await client.post(
        url, json={"input": "x", "max_steps": 26}, headers=auth_header(key)
    )
    assert too_many_steps.status_code == 400
    assert too_many_steps.json()["error"]["code"] == "max_steps_too_large"

    empty = await client.post(url, json={"input": "   \x00"}, headers=auth_header(key))
    assert empty.status_code == 400
    assert empty.json()["error"]["code"] == "input_empty"

    created = await client.post(url, json={"input": "secret task"}, headers=auth_header(key))
    run_id = created.json()["run_id"]

    assert (await client.get(f"/v1/runs/{run_id}", headers=auth_header(other))).status_code == 404
    assert (
        await client.get(f"/v1/runs/{run_id}/events", headers=auth_header(other))
    ).status_code == 404
    assert (
        await client.post(url, json={"input": "x"}, headers=auth_header(other))
    ).status_code == 404


async def test_cancel_queued_run_sets_flag_and_event(client, session_factory) -> None:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post("/v1/conversations", json={"title": "cancel"}, headers=auth_header(key))
    ).json()
    run = (
        await client.post(
            f"/v1/conversations/{conversation['id']}/runs",
            json={"input": "long task"},
            headers=auth_header(key),
        )
    ).json()

    cancelled = await client.post(f"/v1/runs/{run['run_id']}/cancel", headers=auth_header(key))
    assert cancelled.status_code == 200
    assert cancelled.json()["cancel_requested"] is True
    assert cancelled.json()["status"] == "queued"

    events = await client.get(f"/v1/runs/{run['run_id']}/events", headers=auth_header(key))
    types = [event["type"] for event in events.json()["items"]]
    assert types == ["run.queued", "run.cancel_requested"]

    second = await client.post(f"/v1/runs/{run['run_id']}/cancel", headers=auth_header(key))
    assert second.status_code == 200
    events_again = await client.get(f"/v1/runs/{run['run_id']}/events", headers=auth_header(key))
    assert len(events_again.json()["items"]) == 2


async def test_event_pagination(client, session_factory) -> None:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post("/v1/conversations", json={"title": "events"}, headers=auth_header(key))
    ).json()
    run = (
        await client.post(
            f"/v1/conversations/{conversation['id']}/runs",
            json={"input": "events"},
            headers=auth_header(key),
        )
    ).json()
    await client.post(f"/v1/runs/{run['run_id']}/cancel", headers=auth_header(key))

    page = await client.get(
        f"/v1/runs/{run['run_id']}/events",
        params={"limit": 1},
        headers=auth_header(key),
    )
    body = page.json()
    assert [item["seq"] for item in body["items"]] == [1]
    assert body["next_after_seq"] == 1

    page2 = await client.get(
        f"/v1/runs/{run['run_id']}/events",
        params={"limit": 1, "after_seq": body["next_after_seq"]},
        headers=auth_header(key),
    )
    assert [item["seq"] for item in page2.json()["items"]] == [2]
