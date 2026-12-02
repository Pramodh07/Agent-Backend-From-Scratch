"""SQL safety policy enforced with an AST, not string matching.

The agent may only run a single read-only ``SELECT`` (including ``UNION`` and
``WITH`` queries) against an explicit table allowlist. Writes, DDL, transaction
control, locking clauses and dangerous server functions are rejected. A row cap
is injected so a query can never return an unbounded result set.

The database also grants the analytics role ``SELECT`` only; this policy is the
application-level layer in front of that defence in depth.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

_ALLOWED_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)

_FORBIDDEN_NODES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.Copy,
    exp.Merge,
    exp.TruncateTable,
    exp.Grant,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Set,
    exp.Analyze,
)

_MAX_SQL_LENGTH = 100_000


class SQLPolicyError(ValueError):
    """A statement violated the read-only SQL policy."""


def _function_name(node: exp.Func) -> str:
    raw = (
        str(node.this) if isinstance(node, exp.Anonymous) else str(node.sql_name())  # type: ignore[no-untyped-call]
    )
    return raw.rsplit(".", 1)[-1].lower()


def _cte_names(statement: exp.Expression) -> set[str]:
    return {cte.alias_or_name.lower() for cte in statement.find_all(exp.CTE)}


def _reject_writes(statement: exp.Expression) -> None:
    for node in statement.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise SQLPolicyError(
                f"Only read-only SELECT statements are allowed (found {type(node).__name__})."
            )
        if isinstance(node, (exp.Into, exp.Lock)):
            raise SQLPolicyError("SELECT ... INTO and row locking clauses are not allowed.")


def _check_tables(statement: exp.Expression, allowed_tables: list[str]) -> None:
    allowed = {name.lower() for name in allowed_tables}
    ctes = _cte_names(statement)
    for table in statement.find_all(exp.Table):
        name = table.name
        if not name:
            raise SQLPolicyError("A table in the query could not be resolved.")
        lowered = name.lower()
        if lowered in ctes:
            continue
        if table.db and table.db.lower() not in {"public"}:
            raise SQLPolicyError(f"Schema-qualified table '{table.db}.{name}' is not allowed.")
        if table.catalog:
            raise SQLPolicyError(f"Cross-database table '{table.catalog}.{name}' is not allowed.")
        if lowered not in allowed:
            raise SQLPolicyError(f"Table '{name}' is not in the allowlist: {sorted(allowed)}.")


def _check_functions(statement: exp.Expression, denied_functions: list[str]) -> None:
    denied = {name.lower() for name in denied_functions}
    for node in statement.find_all(exp.Func):
        name = _function_name(node)
        if name in denied:
            raise SQLPolicyError(f"Function '{name}' is not allowed.")


def _enforce_limit(statement: exp.Expression, max_rows: int) -> exp.Expression:
    limit = statement.args.get("limit")
    existing: int | None = None
    if isinstance(limit, exp.Limit):
        expression = limit.expression
        if isinstance(expression, exp.Literal) and expression.is_int:
            try:
                existing = int(expression.this)
            except (TypeError, ValueError):
                existing = None
    if (existing is None or existing > max_rows) and isinstance(statement, exp.Query):
        return statement.limit(max_rows)
    return statement


def validate_sql(
    sql: str, *, allowed_tables: list[str], denied_functions: list[str], max_rows: int
) -> str:
    """Validate ``sql`` and return a normalised, row-capped statement.

    Raises :class:`SQLPolicyError` with a model-safe message on any violation.
    """

    if not isinstance(sql, str) or not sql.strip():
        raise SQLPolicyError("SQL must be a non-empty string.")
    if len(sql) > _MAX_SQL_LENGTH:
        raise SQLPolicyError(f"SQL exceeds the {_MAX_SQL_LENGTH} character limit.")

    try:
        statements = sqlglot.parse(sql, read="postgres")
    except sqlglot.errors.ParseError as exc:
        raise SQLPolicyError(f"SQL could not be parsed: {exc}") from exc

    statements = [statement for statement in statements if statement is not None]
    if len(statements) != 1:
        raise SQLPolicyError("Exactly one SQL statement is allowed.")
    statement = statements[0]

    if not isinstance(statement, _ALLOWED_ROOTS):
        raise SQLPolicyError(
            f"Only read-only SELECT statements are allowed (found {type(statement).__name__})."
        )

    _reject_writes(statement)
    _check_tables(statement, allowed_tables)
    _check_functions(statement, denied_functions)
    capped = _enforce_limit(statement, max_rows)
    return capped.sql(dialect="postgres")


__all__ = ["SQLPolicyError", "validate_sql"]
