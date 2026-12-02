"""Shared test fixtures.

Integration tests use testcontainers when available, or the explicit
TEST_DATABASE_URL / TEST_REDIS_URL endpoints (used by CI service containers and
by developers without Docker).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any


# Settings require these before any app module is imported. Tests always use
# explicit Settings objects, but app.main creates a module-level app at import.
def _default_test_db(name: str) -> str:
    host = "localhost"
    user = "postgres"
    password = "postgres"
    return f"postgresql+asyncpg://{user}:{password}@{host}:5432/{name}"


os.environ.setdefault(
    "DATABASE_URL", os.environ.get("TEST_DATABASE_URL", _default_test_db("agent_test"))
)
os.environ.setdefault(
    "SAMPLE_DATABASE_URL",
    os.environ.get("TEST_SAMPLE_DATABASE_URL", _default_test_db("agent_test_sample")),
)
os.environ.setdefault("REDIS_URL", os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15"))
os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "test-internal-token")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("LOG_LEVEL", "WARNING")
os.environ.setdefault("OTEL_EXPORTER", "none")

import httpx
import pytest
import pytest_asyncio
from redis.asyncio import Redis
from sqlalchemy import text

from app.core.config import Settings
from app.db.base import Base
from app.db.session import SessionFactory, create_engine, create_session_factory
from app.main import create_app


def _normalise(url: str) -> str:
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url.removeprefix("postgresql://")
    if url.startswith("postgresql+psycopg2://"):
        return "postgresql+asyncpg://" + url.removeprefix("postgresql+psycopg2://")
    return url


_SAMPLE_DB_DIR = Path(__file__).resolve().parents[1] / "sample_db"


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    explicit = os.getenv("TEST_DATABASE_URL")
    if explicit:
        yield _normalise(explicit)
        return
    try:
        from testcontainers.postgres import PostgresContainer

        container = PostgresContainer("postgres:16-alpine", driver="asyncpg")
        container.start()
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"Docker unavailable and TEST_DATABASE_URL unset: {exc}")
    try:
        yield _normalise(container.get_connection_url())
    finally:  # pragma: no cover - environment dependent
        container.stop()


@pytest.fixture(scope="session")
def redis_url() -> Iterator[str]:
    explicit = os.getenv("TEST_REDIS_URL")
    if explicit:
        yield explicit
        return
    try:
        from testcontainers.redis import RedisContainer

        container = RedisContainer("redis:7-alpine")
        container.start()
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"Docker unavailable and TEST_REDIS_URL unset: {exc}")
    try:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(6379)
        yield f"redis://{host}:{port}/0"
    finally:  # pragma: no cover - environment dependent
        container.stop()


@pytest_asyncio.fixture(scope="session")
async def sample_engine(pg_url: str) -> AsyncIterator[tuple[Any, str]]:
    """Load the analytics sample schema and yield its engine and URL.

    Prefers ``TEST_SAMPLE_DATABASE_URL`` and falls back to the main test
    database so a developer without a second Postgres still runs the suite.
    """

    explicit = os.getenv("TEST_SAMPLE_DATABASE_URL")
    candidates: list[str] = []
    if explicit:
        candidates.append(_normalise(explicit))
    if pg_url not in candidates:
        candidates.append(pg_url)

    last_error: Exception | None = None
    for url in candidates:
        eng = create_engine(url, pool_size=5, max_overflow=5)
        try:
            await _init_sample_database(eng)
        except Exception as exc:  # pragma: no cover - environment dependent
            last_error = exc
            await eng.dispose()
            continue
        try:
            yield eng, url
        finally:
            await eng.dispose()
        return
    pytest.skip(f"sample database unavailable: {last_error}")


async def _init_sample_database(engine: Any) -> None:
    async with engine.begin() as conn:
        for filename in ("01_schema.sql", "02_seed.sql"):
            script = (_SAMPLE_DB_DIR / filename).read_text(encoding="utf-8")
            without_comments = "\n".join(
                line for line in script.splitlines() if not line.strip().startswith("--")
            )
            for statement in without_comments.split(";"):
                if statement.strip():
                    await conn.execute(text(statement))


@pytest_asyncio.fixture(scope="session")
async def engine(pg_url: str) -> AsyncIterator[Any]:
    eng = create_engine(pg_url, pool_size=5, max_overflow=5)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture(scope="session")
async def session_factory(engine: Any) -> SessionFactory:
    return create_session_factory(engine)


@pytest_asyncio.fixture(scope="session")
async def redis_client(redis_url: str) -> AsyncIterator[Redis]:
    client = Redis.from_url(redis_url, decode_responses=True)
    await client.flushdb()
    yield client
    await client.aclose()


@pytest_asyncio.fixture
async def session(session_factory: SessionFactory) -> AsyncIterator[Any]:
    async with session_factory() as db_session:
        yield db_session


@pytest.fixture
def test_settings(pg_url: str, redis_url: str) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        log_level="WARNING",
        database_url=pg_url,
        sample_database_url=pg_url,
        redis_url=redis_url,
        internal_service_token="test-internal-token",
        llm_provider="fake",
        llm_model="fake-model",
        fake_llm_script=None,
        web_search_provider="fake",
        otel_exporter="none",
        sse_keepalive_seconds=0.2,
        rate_limit_per_minute=10_000,
    )


class RecordingEnqueuer:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, uuid.UUID]] = []
        self.closed = False

    async def enqueue(self, function: str, run_id: uuid.UUID) -> None:
        self.jobs.append((function, run_id))

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def enqueuer() -> RecordingEnqueuer:
    return RecordingEnqueuer()


@pytest.fixture
def app(
    test_settings: Settings,
    session_factory: SessionFactory,
    redis_client: Redis,
    enqueuer: RecordingEnqueuer,
) -> Any:
    return create_app(
        test_settings,
        session_factory=session_factory,
        redis_client=redis_client,
        enqueuer=enqueuer,
    )


@pytest_asyncio.fixture
async def client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
            yield http_client


async def _truncate(engine: Any, redis: Redis) -> None:
    tables = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    if tables:
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    await redis.flushdb()


@pytest_asyncio.fixture(autouse=True)
async def isolated_state(request: pytest.FixtureRequest) -> AsyncIterator[None]:
    """Clean DB/Redis around every integration-marked test."""

    if request.node.get_closest_marker("integration") is None:
        yield
        return
    eng = request.getfixturevalue("engine")
    redis = request.getfixturevalue("redis_client")
    await _truncate(eng, redis)
    yield
    await _truncate(eng, redis)
