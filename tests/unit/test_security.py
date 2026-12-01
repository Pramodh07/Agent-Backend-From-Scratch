from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.core.security import display_prefix, generate_api_key, hash_api_key, verify_api_key
from app.db.models.api_key import ApiKey
from app.repositories.api_keys import ApiKeyRepository


def test_generate_api_key_has_prefix_and_entropy() -> None:
    keys = {generate_api_key() for _ in range(100)}
    assert len(keys) == 100
    assert all(key.startswith("sk_live_") for key in keys)
    assert all(len(key) > 40 for key in keys)


def test_hash_is_deterministic_and_not_plaintext() -> None:
    key = generate_api_key()
    digest = hash_api_key(key)
    assert digest == hash_api_key(key)
    assert len(digest) == 64
    assert key not in digest


def test_verify_api_key_constant_time_helper() -> None:
    key = generate_api_key()
    digest = hash_api_key(key)
    assert verify_api_key(key, digest)
    assert not verify_api_key(key + "x", digest)
    assert not verify_api_key(generate_api_key(), digest)


def test_display_prefix() -> None:
    key = "sk_live_abcdefghijklmnop"
    assert display_prefix(key, 12) == "sk_live_abcd"


@pytest.mark.integration
async def test_api_key_repository_roundtrip(session_factory, isolated_state) -> None:
    key = generate_api_key()
    async with session_factory() as session:
        created = await ApiKeyRepository.create(
            session, name="repo", key_hash=hash_api_key(key), prefix=display_prefix(key)
        )
        await session.commit()
        found = await ApiKeyRepository.get_by_hash(session, hash_api_key(key))
        assert found is not None
        assert found.id == created.id
        assert found.is_active

        found.is_active = False
        await session.commit()
        assert found.last_used_at is None
        found.last_used_at = datetime.now(UTC)
        await session.commit()

    async with session_factory() as session:
        rows = (await session.execute(select(ApiKey))).scalars().all()
        assert len(rows) == 1
        assert rows[0].id == created.id
        assert isinstance(rows[0].id, uuid.UUID)
