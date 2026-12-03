"""Atomic Redis sliding-window rate limiting.

One sorted set per API key holds the timestamps of accepted requests. A Lua
script removes expired members, counts the remainder and adds the current
request in one round trip, so concurrent requests cannot exceed the window
through a read-then-write race.

If Redis is unavailable the limiter fails open and logs: the API-key check is
the security boundary, while the limiter protects shared capacity. A Redis
outage must not take every authenticated endpoint down with it.
"""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass
from typing import Any, cast

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.logging import get_logger

_log = get_logger(__name__)

WINDOW_MS = 60_000

# KEYS[1] = sorted-set key
# ARGV[1] = now in ms, ARGV[2] = window in ms, ARGV[3] = limit, ARGV[4] = member
# -> {allowed (1/0), current count, oldest score when denied}
_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', key, 0, now - window)
local count = redis.call('ZCARD', key)
if count >= limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local oldest_score = 0
  if oldest[2] then
    oldest_score = tonumber(oldest[2])
  end
  return {0, count, oldest_score}
end
redis.call('ZADD', key, now, member)
redis.call('PEXPIRE', key, window)
return {1, count + 1, 0}
"""


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after_s: int


class RateLimiter:
    @staticmethod
    async def check(
        redis: Redis,
        *,
        key: str,
        limit: int,
        window_s: int = 60,
        now_ms: int | None = None,
    ) -> RateLimitResult:
        if limit <= 0:
            return RateLimitResult(allowed=True, remaining=0, retry_after_s=0)

        now = int(time.time() * 1000) if now_ms is None else now_ms
        window = max(1, window_s) * 1000
        member = f"{now}:{uuid.uuid4().hex}"
        try:
            raw = await cast(Any, redis).eval(
                _LUA, 1, f"ratelimit:{key}", now, window, limit, member
            )
        except RedisError:
            _log.warning("rate_limit.redis_unavailable")
            return RateLimitResult(allowed=True, remaining=limit, retry_after_s=0)

        result = cast(list[Any], raw)
        allowed = int(result[0]) == 1
        count = int(result[1])
        if allowed:
            return RateLimitResult(allowed=True, remaining=max(0, limit - count), retry_after_s=0)
        oldest = int(result[2]) if len(result) > 2 else now
        retry_after_s = max(1, math.ceil((oldest + window - now) / 1000))
        return RateLimitResult(allowed=False, remaining=0, retry_after_s=retry_after_s)


__all__ = ["RateLimitResult", "RateLimiter"]
