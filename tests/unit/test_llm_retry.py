from __future__ import annotations

import asyncio

import pytest

from app.agent.llm.base import (
    LLMRequest,
    LLMResponse,
    LLMTransientError,
    LLMValidationError,
    Usage,
)
from app.agent.llm.retry import complete_with_retries


class FlakyClient:
    def __init__(self, failures: int, *, delay: float = 0.0) -> None:
        self.failures = failures
        self.calls = 0
        self.delay = delay

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.calls <= self.failures:
            raise LLMTransientError("temporary")
        return LLMResponse(content="ok", usage=Usage(), model="fake-model")


class ValidationFailClient:
    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise LLMValidationError("bad request")


def _request() -> LLMRequest:
    return LLMRequest(model="fake-model", system="s", messages=[])


async def test_retries_transient_failures_then_succeeds() -> None:
    client = FlakyClient(2)
    response = await complete_with_retries(
        client,
        _request(),
        max_attempts=3,
        timeout_s=1,
        base_delay_s=0,
        jitter=lambda: 0.0,
    )
    assert response.content == "ok"
    assert client.calls == 3


async def test_gives_up_after_max_attempts() -> None:
    client = FlakyClient(5)
    with pytest.raises(LLMTransientError):
        await complete_with_retries(
            client,
            _request(),
            max_attempts=2,
            timeout_s=1,
            base_delay_s=0,
            jitter=lambda: 0.0,
        )
    assert client.calls == 2


async def test_timeout_is_retried_and_reported() -> None:
    client = FlakyClient(0, delay=0.2)
    with pytest.raises(LLMTransientError) as exc_info:
        await complete_with_retries(
            client,
            _request(),
            max_attempts=1,
            timeout_s=0.01,
            base_delay_s=0,
            jitter=lambda: 0.0,
        )
    assert "timed out" in str(exc_info.value)
    assert client.calls == 1


async def test_validation_errors_are_not_retried() -> None:
    with pytest.raises(LLMValidationError):
        await complete_with_retries(
            ValidationFailClient(),
            _request(),
            max_attempts=3,
            timeout_s=1,
            base_delay_s=0,
            jitter=lambda: 0.0,
        )
