"""Central configuration. Everything comes from environment variables.

No secret is ever hard-coded: required secrets have no defaults, so a missing
environment fails fast at startup instead of silently running insecurely.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelPrice(BaseModel):
    """USD per million tokens for one model."""

    input_per_mtok: float = Field(ge=0)
    output_per_mtok: float = Field(ge=0)


def _default_prices() -> dict[str, ModelPrice]:
    return {
        "fake-model": ModelPrice(input_per_mtok=0.0, output_per_mtok=0.0),
        "gpt-4o-mini": ModelPrice(input_per_mtok=0.15, output_per_mtok=0.60),
        "gpt-4o": ModelPrice(input_per_mtok=2.50, output_per_mtok=10.00),
        "claude-3-5-sonnet-20241022": ModelPrice(input_per_mtok=3.00, output_per_mtok=15.00),
        "claude-sonnet-4-20250514": ModelPrice(input_per_mtok=3.00, output_per_mtok=15.00),
    }


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- runtime -----------------------------------------------------------
    app_env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    service_name: str = "agent-backend"

    # --- infrastructure ----------------------------------------------------
    database_url: str
    sample_database_url: str
    redis_url: str
    arq_queue_name: str = "agent-backend"

    # --- auth --------------------------------------------------------------
    api_key_prefix: str = "sk_live_"
    sse_allow_query_auth: bool = False

    # --- limits ------------------------------------------------------------
    max_input_chars: int = 8000
    rate_limit_per_minute: int = Field(default=60, ge=0)
    max_steps_default: int = 10
    max_steps_hard_cap: int = 25
    token_budget_default: int = 50_000
    run_wall_clock_timeout_s: int = 300
    tool_timeout_s: float = 15.0
    max_tool_output_bytes: int = 32_768
    unknown_tool_error_limit: int = 2
    final_answer_retries: int = 2

    # --- context -----------------------------------------------------------
    context_recent_messages: int = 20
    context_token_cap: int = 8000
    summary_threshold_tokens: int = 12_000

    # --- LLM ---------------------------------------------------------------
    llm_provider: Literal["fake", "anthropic", "openai"] = "fake"
    llm_model: str = "fake-model"
    llm_timeout_s: float = 60.0
    llm_max_retries: int = 3
    llm_max_output_tokens: int = Field(default=1024, ge=16, le=8192)
    fake_llm_script: str | None = None
    anthropic_api_key: SecretStr | None = None
    anthropic_base_url: str = "https://api.anthropic.com"
    openai_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    model_prices: dict[str, ModelPrice] = Field(default_factory=_default_prices)

    # --- approvals ---------------------------------------------------------
    approval_ttl_hours: int = Field(default=24, ge=1)
    approval_expiry_cron_minutes: int = Field(default=5, ge=1, le=60)

    # --- search / fetch ----------------------------------------------------
    web_search_provider: Literal["fake", "tavily"] = "fake"
    tavily_api_key: SecretStr | None = None
    web_search_max_results: int = 5
    fetch_url_timeout_s: float = 10.0
    fetch_url_max_bytes: int = 1_048_576
    fetch_url_max_redirects: int = 3
    fetch_url_allowed_content_types: list[str] = Field(
        default_factory=lambda: [
            "text/html",
            "text/plain",
            "application/json",
            "application/xhtml+xml",
        ]
    )

    # --- SQL policy --------------------------------------------------------
    sql_allowed_tables: list[str] = Field(
        default_factory=lambda: ["customers", "orders", "products"]
    )
    sql_denied_functions: list[str] = Field(
        default_factory=lambda: [
            "pg_sleep",
            "pg_read_file",
            "pg_read_binary_file",
            "pg_ls_dir",
            "pg_stat_file",
            "pg_terminate_backend",
            "pg_cancel_backend",
            "dblink",
            "dblink_exec",
            "lo_import",
            "lo_export",
            "set_config",
            "pg_reload_conf",
            "pg_rotate_logfile",
            "copy",
        ]
    )
    sql_max_rows: int = 100
    sql_max_bytes: int = 32_768
    sql_statement_timeout_ms: int = 5000

    # --- internal services / redaction ------------------------------------
    mock_internal_api_url: str = "http://localhost:8100"
    internal_service_token: SecretStr
    redact_emails: bool = False
    extra_redaction_secrets: list[str] = Field(default_factory=list)

    # --- observability -----------------------------------------------------
    otel_exporter: Literal["console", "otlp", "none"] = "console"
    otlp_endpoint: str | None = None
    metrics_enabled: bool = True
    sse_keepalive_seconds: float = 15.0

    @field_validator("database_url", "sample_database_url")
    @classmethod
    def _normalise_db_url(cls, value: str) -> str:
        if value.startswith("postgresql://"):
            return "postgresql+asyncpg://" + value.removeprefix("postgresql://")
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError("must be a postgresql:// or postgresql+asyncpg:// URL")
        return value

    @field_validator("redis_url")
    @classmethod
    def _check_redis_url(cls, value: str) -> str:
        if not (value.startswith("redis://") or value.startswith("rediss://")):
            raise ValueError("must be a redis:// or rediss:// URL")
        return value

    @field_validator("max_steps_hard_cap")
    @classmethod
    def _hard_cap(cls, value: int) -> int:
        if value < 1 or value > 25:
            raise ValueError("max_steps_hard_cap must be between 1 and 25")
        return value

    @model_validator(mode="after")
    def _cross_field(self) -> Settings:
        if self.max_steps_default > self.max_steps_hard_cap:
            raise ValueError("max_steps_default cannot exceed max_steps_hard_cap")
        if self.llm_provider == "anthropic" and self.anthropic_api_key is None:
            raise ValueError("ANTHROPIC_API_KEY is required when LLM_PROVIDER=anthropic")
        if self.llm_provider == "openai" and self.openai_api_key is None:
            raise ValueError("OPENAI_API_KEY is required when LLM_PROVIDER=openai")
        if self.web_search_provider == "tavily" and self.tavily_api_key is None:
            raise ValueError("TAVILY_API_KEY is required when WEB_SEARCH_PROVIDER=tavily")
        if self.fetch_url_max_bytes > 10 * 1024 * 1024:
            raise ValueError("fetch_url_max_bytes above 10MB is not allowed")
        if self.sse_keepalive_seconds < 0.05:
            raise ValueError("sse_keepalive_seconds must be >= 0.05")
        return self

    @property
    def llm_price(self) -> ModelPrice:
        return self.model_prices.get(
            self.llm_model, ModelPrice(input_per_mtok=0.0, output_per_mtok=0.0)
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


def clear_settings_cache() -> None:
    get_settings.cache_clear()
