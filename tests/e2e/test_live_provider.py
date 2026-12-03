"""Opt-in smoke tests against real provider APIs.

Run only when you have credentials:

    LIVE_LLM_API_KEY=... LIVE_LLM_MODEL=claude-3-5-sonnet-20241022 \
        uv run pytest -m live

The regular suite (``-m "not live"``) skips these without touching the network.
"""

from __future__ import annotations

import os

import pytest

from app.agent.llm.anthropic_client import AnthropicClient
from app.agent.llm.base import ChatMessage, LLMRequest
from app.agent.llm.openai_client import OpenAIClient

pytestmark = pytest.mark.live


def _live_key() -> str:
    key = os.getenv("LIVE_LLM_API_KEY")
    if not key:
        pytest.skip("LIVE_LLM_API_KEY is not set")
    return key


def _live_model() -> str:
    model = os.getenv("LIVE_LLM_MODEL")
    if not model:
        pytest.skip("LIVE_LLM_MODEL is not set")
    return model


def _request() -> LLMRequest:
    return LLMRequest(
        model=_live_model(),
        system="You are a terse assistant. Answer in one short sentence.",
        messages=[ChatMessage(role="user", content="Say hello.")],
        tools=[],
        max_output_tokens=64,
    )


async def test_live_anthropic_provider() -> None:
    client = AnthropicClient(
        api_key=_live_key(),
        base_url=os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
        timeout_s=60.0,
    )
    response = await client.complete(_request())
    assert response.content.strip()
    assert response.usage.output_tokens > 0


async def test_live_openai_provider() -> None:
    client = OpenAIClient(
        api_key=_live_key(),
        base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        timeout_s=60.0,
    )
    response = await client.complete(_request())
    assert response.content.strip()
    assert response.usage.output_tokens > 0
