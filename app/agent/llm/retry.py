"""LLM call timeout and retry with exponential backoff and jitter."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable

from app.agent.llm.base import LLMClient, LLMRequest, LLMResponse, LLMTransientError


async def complete_with_retries(
    client: LLMClient,
    request: LLMRequest,
    *,
    max_attempts: int = 3,
    timeout_s: float = 60.0,
    base_delay_s: float = 0.25,
    jitter: Callable[[], float] = random.random,
) -> LLMResponse:
    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return await asyncio.wait_for(client.complete(request), timeout=timeout_s)
        except (LLMTransientError, TimeoutError) as exc:
            last_error = exc
            if attempt >= max_attempts:
                break
            delay = base_delay_s * (2 ** (attempt - 1)) * (0.5 + jitter())
            await asyncio.sleep(delay)
    if isinstance(last_error, LLMTransientError):
        raise last_error
    raise LLMTransientError(f"LLM call timed out after {max_attempts} attempts") from last_error
