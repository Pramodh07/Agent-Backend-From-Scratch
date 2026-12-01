from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.security import display_prefix, generate_api_key, hash_api_key
from app.db.models.api_key import ApiKey
from app.repositories.api_keys import ApiKeyRepository

pytestmark = pytest.mark.integration


async def _create_key(session_factory, name: str = "test", active: bool = True) -> str:
    key = generate_api_key()
    async with session_factory() as session:
        row = await ApiKeyRepository.create(
            session,
            name=name,
            key_hash=hash_api_key(key),
            prefix=display_prefix(key),
        )
        row.is_active = active
        await session.commit()
    return key


async def test_missing_key_returns_envelope(client) -> None:
    response = await client.get("/v1/whoami")
    assert response.status_code == 401
    body = response.json()
    assert body["error"]["code"] == "unauthorized"
    assert body["error"]["request_id"]
    assert response.headers["x-request-id"] == body["error"]["request_id"]
    assert response.headers["www-authenticate"] == "Bearer"


async def test_malformed_header_returns_401(client) -> None:
    response = await client.get("/v1/whoami", headers={"Authorization": "Basic abc"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


async def test_unknown_key_returns_401(client) -> None:
    response = await client.get(
        "/v1/whoami", headers={"Authorization": f"Bearer {generate_api_key()}"}
    )
    assert response.status_code == 401


async def test_inactive_key_returns_401(client, session_factory) -> None:
    key = await _create_key(session_factory, active=False)
    response = await client.get("/v1/whoami", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 401


async def test_valid_key_returns_identity_and_updates_last_used(client, session_factory) -> None:
    key = await _create_key(session_factory, name="alice")
    response = await client.get("/v1/whoami", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "alice"
    assert body["prefix"] == display_prefix(key)
    assert body["id"]

    async with session_factory() as session:
        row = (
            await session.execute(select(ApiKey).where(ApiKey.key_hash == hash_api_key(key)))
        ).scalar_one()
        assert row.last_used_at is not None


async def test_request_id_is_echoed(client) -> None:
    response = await client.get("/health/live", headers={"X-Request-ID": "req-123"})
    assert response.status_code == 200
    assert response.headers["x-request-id"] == "req-123"


async def test_request_id_is_replaced_when_invalid(client) -> None:
    response = await client.get("/health/live", headers={"X-Request-ID": "bad id with spaces"})
    assert response.headers["x-request-id"] != "bad id with spaces"
    assert len(response.headers["x-request-id"]) == 32


async def test_health_ready_and_metrics(client) -> None:
    ready = await client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"database": "ok", "redis": "ok"}

    metrics = await client.get("/metrics")
    assert metrics.status_code == 200
    assert "agent_runs_total" in metrics.text


async def test_not_found_uses_error_envelope(client) -> None:
    response = await client.get("/v1/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "http_error"
