from __future__ import annotations

import uuid
from typing import Any, cast

import pytest
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.services.rate_limit import RateLimiter


class BrokenRedis:
    async def eval(self, *args: Any) -> Any:
        raise RedisError("redis down")


async def test_sliding_window_allows_limit_then_rejects(redis_client: Redis) -> None:
    key = f"unit:{uuid.uuid4()}"
    try:
        first = await RateLimiter.check(redis_client, key=key, limit=2, now_ms=1_000_000)
        second = await RateLimiter.check(redis_client, key=key, limit=2, now_ms=1_000_000)
        third = await RateLimiter.check(redis_client, key=key, limit=2, now_ms=1_000_000)

        assert first.allowed and first.remaining == 1
        assert second.allowed and second.remaining == 0
        assert not third.allowed
        assert third.retry_after_s == 60
    finally:
        await redis_client.delete(f"ratelimit:{key}")


async def test_window_slides_after_expiry(redis_client: Redis) -> None:
    key = f"unit:{uuid.uuid4()}"
    try:
        await RateLimiter.check(redis_client, key=key, limit=1, now_ms=1_000_000)
        denied = await RateLimiter.check(redis_client, key=key, limit=1, now_ms=1_030_000)
        assert not denied.allowed
        assert denied.retry_after_s == 30

        allowed = await RateLimiter.check(redis_client, key=key, limit=1, now_ms=1_060_001)
        assert allowed.allowed
    finally:
        await redis_client.delete(f"ratelimit:{key}")


async def test_keys_are_isolated(redis_client: Redis) -> None:
    first_key = f"unit:{uuid.uuid4()}"
    second_key = f"unit:{uuid.uuid4()}"
    try:
        assert (
            await RateLimiter.check(redis_client, key=first_key, limit=1, now_ms=1_000_000)
        ).allowed
        assert not (
            await RateLimiter.check(redis_client, key=first_key, limit=1, now_ms=1_000_000)
        ).allowed
        assert (
            await RateLimiter.check(redis_client, key=second_key, limit=1, now_ms=1_000_000)
        ).allowed
    finally:
        await redis_client.delete(f"ratelimit:{first_key}", f"ratelimit:{second_key}")


async def test_limit_zero_disables_limiting_without_touching_redis() -> None:
    result = await RateLimiter.check(cast(Redis, BrokenRedis()), key="disabled", limit=0)
    assert result.allowed


async def test_redis_failure_fails_open() -> None:
    result = await RateLimiter.check(cast(Redis, BrokenRedis()), key="broken", limit=5)
    assert result.allowed
    assert result.remaining == 5


@pytest.mark.parametrize("limit", [-1, 0])
async def test_non_positive_limit_is_unlimited(limit: int) -> None:
    result = await RateLimiter.check(cast(Redis, BrokenRedis()), key="unlimited", limit=limit)
    assert result.allowed
