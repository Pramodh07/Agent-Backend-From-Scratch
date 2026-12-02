"""ARQ worker: process entry points for run execution and resume.

The worker owns its engine, Redis client and executor. ``execute_run`` is also
used for resumes because the executor is itself resumable: it inspects durable
state instead of assuming a fresh run.
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar

from arq.connections import RedisSettings
from redis.asyncio import Redis

from app.agent.llm.factory import build_llm
from app.agent.loop import AgentExecutor
from app.agent.tools.factory import ToolRuntime, build_tools
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.metrics import configure_metrics
from app.core.redaction import configure_redaction
from app.db.session import create_engine, create_session_factory

_settings = get_settings()


async def execute_run(ctx: dict[str, Any], run_id: str) -> None:
    executor: AgentExecutor = ctx["executor"]
    await executor.execute(uuid.UUID(run_id))


async def resume_run(ctx: dict[str, Any], run_id: str) -> None:
    executor: AgentExecutor = ctx["executor"]
    await executor.execute(uuid.UUID(run_id))


async def startup(ctx: dict[str, Any]) -> None:
    configure_logging(_settings.log_level)
    configure_redaction(
        redact_emails=_settings.redact_emails,
        extra_secrets=[
            _settings.internal_service_token.get_secret_value(),
            *_settings.extra_redaction_secrets,
        ],
    )
    tool_runtime = build_tools(_settings)
    configure_metrics(models=_settings.model_prices.keys(), tools=tool_runtime.registry.names())
    engine = create_engine(_settings.database_url)
    redis = Redis.from_url(_settings.redis_url, decode_responses=True)
    executor = AgentExecutor(
        settings=_settings,
        engine=engine,
        session_factory=create_session_factory(engine),
        redis=redis,
        llm=build_llm(_settings),
        tools=tool_runtime.registry,
    )
    ctx.update(
        settings=_settings,
        engine=engine,
        redis=redis,
        tools=tool_runtime.registry,
        tool_runtime=tool_runtime,
        executor=executor,
    )


async def shutdown(ctx: dict[str, Any]) -> None:
    redis: Redis | None = ctx.get("redis")
    engine = ctx.get("engine")
    runtime: ToolRuntime | None = ctx.get("tool_runtime")
    if runtime is not None:
        await runtime.aclose()
    if redis is not None:
        await redis.aclose()
    if engine is not None:
        await engine.dispose()
    ctx.clear()


class WorkerSettings:
    functions: ClassVar[list[Any]] = [execute_run, resume_run]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(_settings.redis_url)
    max_jobs = 10
    job_timeout = 600
    keep_result = 3600
    health_check_interval = 30
