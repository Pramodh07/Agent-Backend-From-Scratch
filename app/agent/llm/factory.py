"""LLM client construction from settings."""

from __future__ import annotations

from app.agent.llm.base import LLMClient
from app.agent.llm.fake import FakeLLMClient, final_response, load_script
from app.core.config import Settings


def build_llm(settings: Settings) -> LLMClient:
    if settings.llm_provider == "fake":
        if settings.fake_llm_script:
            return FakeLLMClient(
                script=load_script(settings.fake_llm_script),
                default=final_response(answer="No scripted response was available."),
            )
        return FakeLLMClient()
    if settings.llm_provider == "anthropic":
        from app.agent.llm.anthropic_client import AnthropicClient

        assert settings.anthropic_api_key is not None
        return AnthropicClient(
            api_key=settings.anthropic_api_key.get_secret_value(),
            base_url=settings.anthropic_base_url,
            timeout_s=settings.llm_timeout_s,
        )
    from app.agent.llm.openai_client import OpenAIClient

    assert settings.openai_api_key is not None
    return OpenAIClient(
        api_key=settings.openai_api_key.get_secret_value(),
        base_url=settings.openai_base_url,
        timeout_s=settings.llm_timeout_s,
    )
