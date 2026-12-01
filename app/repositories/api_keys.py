"""API key repository."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.api_key import ApiKey


class ApiKeyRepository:
    @staticmethod
    async def create(session: AsyncSession, *, name: str, key_hash: str, prefix: str) -> ApiKey:
        api_key = ApiKey(name=name, key_hash=key_hash, prefix=prefix, is_active=True)
        session.add(api_key)
        await session.flush()
        await session.refresh(api_key)
        return api_key

    @staticmethod
    async def get_by_hash(session: AsyncSession, key_hash: str) -> ApiKey | None:
        result = await session.execute(select(ApiKey).where(ApiKey.key_hash == key_hash))
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_id(session: AsyncSession, api_key_id: uuid.UUID) -> ApiKey | None:
        return await session.get(ApiKey, api_key_id)

    @staticmethod
    async def touch(session: AsyncSession, api_key: ApiKey) -> None:
        api_key.last_used_at = datetime.now(UTC)
        await session.flush()
