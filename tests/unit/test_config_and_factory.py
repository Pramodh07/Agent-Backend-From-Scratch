from __future__ import annotations

import json

import pytest
from pydantic import SecretStr, ValidationError

from app.agent.llm.anthropic_client import AnthropicClient
from app.agent.llm.factory import build_llm
from app.agent.llm.fake import FakeLLMClient
from app.agent.llm.openai_client import OpenAIClient
from app.core.config import ModelPrice, Settings


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "database_url": "postgresql+asyncpg://u:p@localhost/db",  # pragma: allowlist secret
        "sample_database_url": "postgresql+asyncpg://u:p@localhost/db",  # pragma: allowlist secret
        "redis_url": "redis://localhost:6379/0",
        "internal_service_token": "internal-token",
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def test_build_fake_llm_without_script() -> None:
    client = build_llm(make_settings())
    assert isinstance(client, FakeLLMClient)


def test_build_fake_llm_with_script(tmp_path) -> None:
    script = {
        "responses": [
            {
                "when_tool_results": 0,
                "content": "scripted",
                "usage": {"input_tokens": 3, "output_tokens": 2},
            }
        ]
    }
    path = tmp_path / "script.json"
    path.write_text(json.dumps(script), encoding="utf-8")
    client = build_llm(make_settings(fake_llm_script=str(path)))
    assert isinstance(client, FakeLLMClient)


def test_build_real_providers() -> None:
    anthropic = build_llm(
        make_settings(llm_provider="anthropic", anthropic_api_key=SecretStr("key"))
    )
    assert isinstance(anthropic, AnthropicClient)
    openai = build_llm(
        make_settings(
            llm_provider="openai",
            openai_api_key=SecretStr("key"),
            openai_base_url="https://example.test/v1/",
        )
    )
    assert isinstance(openai, OpenAIClient)


def test_database_url_is_normalised() -> None:
    basic_url = "postgresql://u:p@localhost/db"  # pragma: allowlist secret
    settings = make_settings(database_url=basic_url)
    assert settings.database_url == basic_url.replace("postgresql://", "postgresql+asyncpg://")


@pytest.mark.parametrize("field", ["database_url", "sample_database_url"])
def test_database_url_rejects_unknown_driver(field: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(**{field: "mysql://localhost/agent"})


def test_redis_url_validation() -> None:
    assert make_settings(redis_url="rediss://cache:6379/0").redis_url.startswith("rediss://")
    with pytest.raises(ValidationError):
        make_settings(redis_url="http://cache")


def test_limit_cross_field_validation() -> None:
    with pytest.raises(ValidationError):
        make_settings(max_steps_hard_cap=26)
    with pytest.raises(ValidationError):
        make_settings(max_steps_hard_cap=0)
    with pytest.raises(ValidationError):
        make_settings(max_steps_default=26)
    with pytest.raises(ValidationError):
        make_settings(fetch_url_max_bytes=11 * 1024 * 1024)
    with pytest.raises(ValidationError):
        make_settings(sse_keepalive_seconds=0.01)


def test_provider_keys_are_required() -> None:
    with pytest.raises(ValidationError):
        make_settings(llm_provider="anthropic")
    with pytest.raises(ValidationError):
        make_settings(llm_provider="openai")
    with pytest.raises(ValidationError):
        make_settings(web_search_provider="tavily")


def test_llm_price_lookup() -> None:
    settings = make_settings(
        model_prices={
            "custom-model": ModelPrice(input_per_mtok=1.0, output_per_mtok=2.0),
        },
        llm_model="custom-model",
    )
    assert settings.llm_price.input_per_mtok == 1.0
    fallback = make_settings(llm_model="unknown", model_prices={})
    assert fallback.llm_price.input_per_mtok == 0.0
