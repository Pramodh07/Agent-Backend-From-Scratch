from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.cli import create_api_key
from app.core.config import clear_settings_cache
from app.core.security import hash_api_key
from app.db.models.api_key import ApiKey

pytestmark = pytest.mark.integration


async def test_cli_create_api_key_persists_only_hash(
    monkeypatch, pg_url, redis_url, session_factory
) -> None:
    monkeypatch.setenv("DATABASE_URL", pg_url)
    monkeypatch.setenv("REDIS_URL", redis_url)
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "test-internal-token")
    clear_settings_cache()
    try:
        key, key_id = await create_api_key("from-cli")
    finally:
        clear_settings_cache()

    assert key.startswith("sk_live_")
    uuid.UUID(key_id)
    async with session_factory() as session:
        row = (
            await session.execute(select(ApiKey).where(ApiKey.id == uuid.UUID(key_id)))
        ).scalar_one()
        assert row.name == "from-cli"
        assert row.key_hash == hash_api_key(key)
        assert key not in row.key_hash
