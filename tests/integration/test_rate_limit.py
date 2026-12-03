from __future__ import annotations

import httpx
import pytest

from app.main import create_app
from tests.integration.helpers import auth_header, create_tenant_key

pytestmark = pytest.mark.integration


async def test_authenticated_requests_are_rate_limited(
    test_settings, session_factory, redis_client, enqueuer
) -> None:
    settings = test_settings.model_copy(update={"rate_limit_per_minute": 2})
    key, _ = await create_tenant_key(session_factory)
    app = create_app(
        settings,
        session_factory=session_factory,
        redis_client=redis_client,
        enqueuer=enqueuer,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = await client.get("/v1/whoami", headers=auth_header(key))
            second = await client.get("/v1/whoami", headers=auth_header(key))
            limited = await client.get("/v1/whoami", headers=auth_header(key))

    assert first.status_code == 200
    assert second.status_code == 200
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["retry-after"]) >= 1


async def test_rate_limit_is_per_api_key(
    test_settings, session_factory, redis_client, enqueuer
) -> None:
    settings = test_settings.model_copy(update={"rate_limit_per_minute": 1})
    first_key, _ = await create_tenant_key(session_factory, "first")
    second_key, _ = await create_tenant_key(session_factory, "second")
    app = create_app(
        settings,
        session_factory=session_factory,
        redis_client=redis_client,
        enqueuer=enqueuer,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (
                await client.get("/v1/whoami", headers=auth_header(first_key))
            ).status_code == 200
            assert (
                await client.get("/v1/whoami", headers=auth_header(first_key))
            ).status_code == 429
            assert (
                await client.get("/v1/whoami", headers=auth_header(second_key))
            ).status_code == 200
