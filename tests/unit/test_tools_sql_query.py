from __future__ import annotations

import uuid
from typing import Any

from app.agent.tools.base import ToolContext
from app.agent.tools.sql_query import SqlQueryTool
from app.core.config import Settings


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "database_url": (
            "postgresql+asyncpg://user:pass@localhost:5432/agent"  # pragma: allowlist secret
        ),
        "sample_database_url": (
            "postgresql+asyncpg://user:pass@localhost:5432/analytics"  # pragma: allowlist secret
        ),
        "redis_url": "redis://localhost:6379/0",
        "internal_service_token": "unit-test-token",
        "otel_exporter": "none",
    }
    values.update(overrides)
    return Settings(**values)


def make_context() -> ToolContext:
    return ToolContext(
        run_id=uuid.uuid4(),
        tool_call_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        api_key_id=uuid.uuid4(),
        step_index=0,
        llm_call_id="call_1",
    )


class FakeMappingResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return self._rows


class FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def keys(self) -> list[str]:
        return list(self._rows[0]) if self._rows else []

    def mappings(self) -> FakeMappingResult:
        return FakeMappingResult(self._rows)


class FakeConnection:
    def __init__(self, rows: list[dict[str, Any]], error: Exception | None = None) -> None:
        self._rows = rows
        self._error = error
        self.statements: list[str] = []

    async def __aenter__(self) -> FakeConnection:
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False

    def begin(self) -> FakeConnection:
        return self

    async def execute(self, statement: Any) -> FakeResult:
        sql = str(statement)
        self.statements.append(sql)
        if self._error is not None and sql.strip().lower().startswith("select"):
            raise self._error
        return FakeResult(self._rows)


class FakeEngine:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection

    def connect(self) -> FakeConnection:
        return self.connection


async def test_sql_query_executes_with_read_only_timeout_and_limit() -> None:
    connection = FakeConnection([{"id": 1, "name": "Ada"}, {"id": 2, "name": "Grace"}])
    tool = SqlQueryTool(engine=FakeEngine(connection), settings=make_settings())  # type: ignore[arg-type]
    result = await tool.run({"sql": "SELECT id, name FROM customers"}, make_context())

    assert result.ok
    assert result.data == {"row_count": 2, "columns": ["id", "name"]}
    assert connection.statements[0] == "SET TRANSACTION READ ONLY"
    assert connection.statements[1].startswith("SET LOCAL statement_timeout = ")
    assert "LIMIT 100" in connection.statements[2]


async def test_sql_query_rejects_invalid_arguments() -> None:
    connection = FakeConnection([])
    tool = SqlQueryTool(engine=FakeEngine(connection), settings=make_settings())  # type: ignore[arg-type]
    result = await tool.run({"sql": ""}, make_context())
    assert not result.ok
    assert "Invalid sql_query arguments" in result.content
    assert connection.statements == []


async def test_sql_query_rejects_policy_violation() -> None:
    connection = FakeConnection([])
    tool = SqlQueryTool(engine=FakeEngine(connection), settings=make_settings())  # type: ignore[arg-type]
    result = await tool.run({"sql": "DELETE FROM customers"}, make_context())
    assert not result.ok
    assert "rejected by policy" in result.content
    assert connection.statements == []


async def test_sql_query_reports_execution_failure() -> None:
    connection = FakeConnection([], error=RuntimeError("relation missing"))
    tool = SqlQueryTool(engine=FakeEngine(connection), settings=make_settings())  # type: ignore[arg-type]
    result = await tool.run({"sql": "SELECT * FROM customers"}, make_context())
    assert not result.ok
    assert "SQL execution failed" in result.content
    assert "relation missing" in result.content


def test_sql_query_render_truncates_large_payloads() -> None:
    settings = make_settings(sql_max_bytes=32)
    tool = SqlQueryTool(engine=FakeEngine(FakeConnection([])), settings=settings)  # type: ignore[arg-type]
    rendered = tool._render([{"payload": "x" * 200}])
    assert rendered.endswith("[truncated]")
    assert len(rendered.encode("utf-8")) <= 32 + len("\n...[truncated]")
