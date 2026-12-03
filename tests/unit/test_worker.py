from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.workers import arq_worker


async def test_execute_and_resume_delegate_to_executor() -> None:
    calls: list[uuid.UUID] = []

    class FakeExecutor:
        async def execute(self, run_id: uuid.UUID) -> None:
            calls.append(run_id)

    ctx: dict[str, Any] = {"executor": FakeExecutor()}
    first = uuid.uuid4()
    second = uuid.uuid4()
    await arq_worker.execute_run(ctx, str(first))
    await arq_worker.resume_run(ctx, str(second))
    assert calls == [first, second]


async def test_startup_builds_dependencies_and_shutdown_cleans_up(monkeypatch) -> None:
    class FakeEngine:
        def __init__(self) -> None:
            self.disposed = False

        async def dispose(self) -> None:
            self.disposed = True

    class FakeRedis:
        def __init__(self) -> None:
            self.closed = False

        async def aclose(self) -> None:
            self.closed = True

    engine = FakeEngine()
    redis = FakeRedis()
    built: dict[str, Any] = {}

    def fake_create_engine(url: str, **_: Any) -> FakeEngine:
        built["engine_url"] = url
        return engine

    def fake_from_url(url: str, **_: Any) -> FakeRedis:
        built["redis_url"] = url
        return redis

    class FakeLLM:
        pass

    monkeypatch.setattr(arq_worker, "create_engine", fake_create_engine)
    monkeypatch.setattr(arq_worker.Redis, "from_url", staticmethod(fake_from_url))
    monkeypatch.setattr(arq_worker, "build_llm", lambda settings: FakeLLM())

    ctx: dict[str, Any] = {}
    await arq_worker.startup(ctx)

    assert built["engine_url"] == arq_worker._settings.database_url
    assert built["redis_url"] == arq_worker._settings.redis_url
    assert isinstance(ctx["executor"], arq_worker.AgentExecutor)
    assert ctx["engine"] is engine
    assert ctx["redis"] is redis
    assert ctx["settings"] is arq_worker._settings
    assert ctx["session_factory"] is not None
    assert ctx["tools"].names() == [
        "create_ticket",
        "fetch_url",
        "sql_query",
        "web_search",
    ]
    assert ctx["tool_runtime"].registry is ctx["tools"]

    runtime = ctx["tool_runtime"]
    await arq_worker.shutdown(ctx)
    assert engine.disposed
    assert redis.closed
    assert runtime._closers == []
    assert ctx == {}


async def test_shutdown_tolerates_missing_dependencies() -> None:
    ctx: dict[str, Any] = {"unrelated": True}
    await arq_worker.shutdown(ctx)
    assert ctx == {}


def test_worker_settings_are_configured() -> None:
    assert arq_worker.WorkerSettings.functions == [
        arq_worker.execute_run,
        arq_worker.resume_run,
    ]
    assert arq_worker.WorkerSettings.on_startup is arq_worker.startup
    assert arq_worker.WorkerSettings.on_shutdown is arq_worker.shutdown
    assert arq_worker.WorkerSettings.max_jobs == 10
    assert arq_worker.WorkerSettings.job_timeout == 600
    cron_jobs = arq_worker.WorkerSettings.cron_jobs
    assert len(cron_jobs) == 1
    assert cron_jobs[0].coroutine is arq_worker.expire_approvals
    assert cron_jobs[0].minute == set(
        range(0, 60, arq_worker._settings.approval_expiry_cron_minutes)
    )


@pytest.mark.parametrize("run_id", ["not-a-uuid"])
async def test_execute_rejects_invalid_run_ids(run_id: str) -> None:
    class FakeExecutor:
        async def execute(self, value: uuid.UUID) -> None:  # pragma: no cover
            raise AssertionError("must not be called")

    with pytest.raises(ValueError):
        await arq_worker.execute_run({"executor": FakeExecutor()}, run_id)
