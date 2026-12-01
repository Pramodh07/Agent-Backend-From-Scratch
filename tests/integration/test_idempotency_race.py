from __future__ import annotations

import pytest

from app import cli
from app.repositories.runs import RunRepository
from tests.integration.helpers import auth_header, create_tenant_key

pytestmark = pytest.mark.integration


async def _conversation(client, session_factory) -> tuple[str, str]:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post(
            "/v1/conversations", json={"title": "idempotency race"}, headers=auth_header(key)
        )
    ).json()
    return key, conversation["id"]


def _flaky_lookup(monkeypatch) -> None:
    real = RunRepository.get_by_idempotency
    calls = {"count": 0}

    async def flaky(session, *, api_key_id, idempotency_key):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return await real(session, api_key_id=api_key_id, idempotency_key=idempotency_key)

    monkeypatch.setattr(RunRepository, "get_by_idempotency", staticmethod(flaky))


async def test_integrity_error_race_returns_existing_run(
    client, session_factory, enqueuer, monkeypatch
) -> None:
    key, conversation_id = await _conversation(client, session_factory)
    url = f"/v1/conversations/{conversation_id}/runs"
    headers = {**auth_header(key), "Idempotency-Key": "race-key"}
    body = {"input": "same work"}

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 202
    _flaky_lookup(monkeypatch)
    second = await client.post(url, json=body, headers=headers)
    assert second.status_code == 202
    assert second.json()["run_id"] == first.json()["run_id"]
    assert len(enqueuer.jobs) == 1

    detail = (
        await client.get(f"/v1/conversations/{conversation_id}", headers=auth_header(key))
    ).json()
    assert len(detail["messages"]) == 1


async def test_integrity_error_race_with_different_body_conflicts(
    client, session_factory, monkeypatch
) -> None:
    key, conversation_id = await _conversation(client, session_factory)
    url = f"/v1/conversations/{conversation_id}/runs"
    headers = {**auth_header(key), "Idempotency-Key": "race-key-2"}
    first = await client.post(url, json={"input": "first"}, headers=headers)
    assert first.status_code == 202

    _flaky_lookup(monkeypatch)
    second = await client.post(url, json={"input": "different"}, headers=headers)
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "idempotency_conflict"


async def test_cli_created_key_authenticates(client, test_settings, monkeypatch) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: test_settings)
    plaintext, key_id = await cli.create_api_key("cli-created")
    assert plaintext.startswith("sk_live_")
    response = await client.get("/v1/whoami", headers=auth_header(plaintext))
    assert response.status_code == 200
    assert response.json()["name"] == "cli-created"
    assert str(response.json()["id"]) == key_id
