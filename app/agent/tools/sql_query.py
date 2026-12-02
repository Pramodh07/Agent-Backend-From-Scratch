"""Read-only analytics SQL tool, guarded by the AST SQL policy."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agent.guardrails.sql_policy import SQLPolicyError, validate_sql
from app.agent.tools.base import Risk, ToolContext, ToolResult
from app.core.config import Settings

_DESCRIPTION = (
    "Run a single read-only SELECT against the analytics database. "
    "Allowed tables: customers, orders, products. The result is capped and "
    "the query runs in a read-only transaction with a statement timeout."
)


class SqlQueryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sql: str = Field(min_length=1, max_length=100_000)


class SqlQueryTool:
    name = "sql_query"
    description = _DESCRIPTION
    risk: Risk = "read"
    input_schema: dict[str, Any] = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "sql": {
                "type": "string",
                "description": "A single PostgreSQL SELECT statement.",
            }
        },
        "required": ["sql"],
        "additionalProperties": False,
    }

    def __init__(self, *, engine: AsyncEngine, settings: Settings) -> None:
        self._engine = engine
        self._settings = settings

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        try:
            args = SqlQueryArgs.model_validate(arguments)
        except ValidationError as exc:
            return ToolResult.failure(f"Invalid sql_query arguments: {exc.errors()}")
        try:
            safe_sql = validate_sql(
                args.sql,
                allowed_tables=self._settings.sql_allowed_tables,
                denied_functions=self._settings.sql_denied_functions,
                max_rows=self._settings.sql_max_rows,
            )
        except SQLPolicyError as exc:
            return ToolResult.failure(f"SQL rejected by policy: {exc}")
        try:
            columns, rows = await self._execute(safe_sql)
        except Exception as exc:
            return ToolResult.failure(
                f"SQL execution failed ({type(exc).__name__}): {str(exc)[:500]}"
            )
        content = self._render(rows)
        return ToolResult.success(content, data={"row_count": len(rows), "columns": columns})

    async def _execute(self, safe_sql: str) -> tuple[list[str], list[dict[str, Any]]]:
        timeout_ms = int(self._settings.sql_statement_timeout_ms)
        async with self._engine.connect() as connection, connection.begin():
            # Must be the first statement in the transaction.
            await connection.execute(text("SET TRANSACTION READ ONLY"))
            await connection.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
            result = await connection.execute(text(safe_sql))
            columns = list(result.keys())
            rows = [dict(row) for row in result.mappings().all()]
        return columns, rows

    def _render(self, rows: list[dict[str, Any]]) -> str:
        content = json.dumps(rows, default=str, ensure_ascii=False, separators=(",", ":"))
        limit = self._settings.sql_max_bytes
        encoded = content.encode("utf-8")
        if len(encoded) <= limit:
            return content
        return encoded[:limit].decode("utf-8", "ignore") + "\n...[truncated]"


__all__ = ["SqlQueryArgs", "SqlQueryTool"]
