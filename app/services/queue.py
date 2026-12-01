"""Job enqueue abstraction (ARQ in production, recording fake in tests)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Protocol

from arq import ArqRedis, create_pool
from arq.connections import RedisSettings


class Enqueuer(Protocol):
    async def enqueue(self, function: str, run_id: uuid.UUID) -> None: ...

    async def close(self) -> None: ...


class ArqEnqueuer:
    def __init__(self, redis_url: str) -> None:
        self._redis_url = redis_url
        self._pool: ArqRedis | None = None
        self._lock = asyncio.Lock()

    async def _get_pool(self) -> ArqRedis:
        async with self._lock:
            if self._pool is None:
                self._pool = await create_pool(RedisSettings.from_dsn(self._redis_url))
            return self._pool

    async def enqueue(self, function: str, run_id: uuid.UUID) -> None:
        pool = await self._get_pool()
        await pool.enqueue_job(function, str(run_id))

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.aclose()
            self._pool = None
