from __future__ import annotations

import pytest

from app.agent.guardrails.sql_policy import SQLPolicyError, validate_sql

ALLOWED = ["customers", "orders", "products"]
DENIED = ["pg_sleep", "pg_read_file", "dblink"]


def _validate(sql: str, *, max_rows: int = 100) -> str:
    return validate_sql(
        sql,
        allowed_tables=ALLOWED,
        denied_functions=DENIED,
        max_rows=max_rows,
    )


def test_select_is_accepted_and_capped() -> None:
    result = _validate("SELECT id, name FROM customers")
    assert result.upper().startswith("SELECT")
    assert "LIMIT 100" in result.upper()


def test_smaller_existing_limit_is_preserved() -> None:
    result = _validate("SELECT id FROM customers LIMIT 5")
    assert "LIMIT 5" in result
    assert "LIMIT 100" not in result


def test_larger_existing_limit_is_reduced() -> None:
    result = _validate("SELECT id FROM customers LIMIT 5000", max_rows=25)
    assert "LIMIT 25" in result
    assert "5000" not in result


def test_non_integer_limit_is_replaced() -> None:
    result = _validate("SELECT id FROM customers LIMIT ALL", max_rows=10)
    assert "LIMIT 10" in result


def test_union_query_is_allowed_and_capped() -> None:
    result = _validate("SELECT id FROM customers UNION SELECT id FROM orders")
    assert "LIMIT 100" in result.upper()


def test_cte_query_is_allowed() -> None:
    result = _validate(
        "WITH paid AS (SELECT id FROM orders WHERE status = 'paid') SELECT * FROM paid"
    )
    assert result.upper().startswith("WITH")


def test_join_and_aggregate_are_allowed() -> None:
    result = _validate(
        "SELECT c.name, COUNT(o.id) AS orders "
        "FROM customers c JOIN orders o ON o.customer_id = c.id "
        "GROUP BY c.name ORDER BY orders DESC"
    )
    assert "LIMIT 100" in result.upper()


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO customers (name, email, country) VALUES ('x', 'x@example.com', 'US')",
        "UPDATE customers SET name = 'x'",
        "DELETE FROM customers",
        "DROP TABLE customers",
        "CREATE TABLE evil (id INT)",
        "ALTER TABLE customers ADD COLUMN evil INT",
        "TRUNCATE customers",
        "GRANT ALL ON customers TO public",
        "VACUUM customers",
        "COPY customers TO '/tmp/out.csv'",
        "SET statement_timeout = 0",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
    ],
)
def test_writes_and_ddl_are_rejected(sql: str) -> None:
    with pytest.raises(SQLPolicyError):
        _validate(sql)


def test_write_hidden_in_cte_is_rejected() -> None:
    with pytest.raises(SQLPolicyError, match="read-only"):
        _validate("WITH removed AS (DELETE FROM customers RETURNING id) SELECT * FROM removed")


def test_multiple_statements_are_rejected() -> None:
    with pytest.raises(SQLPolicyError, match="Exactly one"):
        _validate("SELECT 1; SELECT 2")


def test_select_into_is_rejected() -> None:
    with pytest.raises(SQLPolicyError):
        _validate("SELECT * INTO copied FROM customers")


def test_row_locking_is_rejected() -> None:
    with pytest.raises(SQLPolicyError):
        _validate("SELECT * FROM customers FOR UPDATE")


def test_nested_row_locking_is_rejected() -> None:
    with pytest.raises(SQLPolicyError):
        _validate("SELECT * FROM (SELECT * FROM customers FOR UPDATE) AS locked")


def test_unknown_table_is_rejected() -> None:
    with pytest.raises(SQLPolicyError, match="allowlist"):
        _validate("SELECT * FROM secrets")


def test_schema_qualified_table_is_rejected() -> None:
    with pytest.raises(SQLPolicyError, match="Schema-qualified"):
        _validate("SELECT * FROM pg_catalog.pg_tables")


def test_public_schema_qualified_table_is_allowed() -> None:
    result = _validate("SELECT * FROM public.customers")
    assert "public.customers" in result


def test_cte_name_is_not_treated_as_a_table() -> None:
    result = _validate("WITH customers AS (SELECT 1 AS id) SELECT * FROM customers")
    assert "LIMIT 100" in result.upper()


def test_denied_function_is_rejected() -> None:
    with pytest.raises(SQLPolicyError, match="pg_sleep"):
        _validate("SELECT pg_sleep(10)")


def test_denied_function_is_case_insensitive() -> None:
    with pytest.raises(SQLPolicyError):
        _validate("SELECT PG_SLEEP(10)")


def test_schema_qualified_denied_function_is_rejected() -> None:
    with pytest.raises(SQLPolicyError, match="pg_read_file"):
        _validate("SELECT pg_catalog.pg_read_file('/etc/passwd')")


def test_ordinary_functions_are_allowed() -> None:
    result = _validate("SELECT COUNT(*), LOWER(name) FROM customers GROUP BY name")
    assert "COUNT" in result.upper()


def test_empty_sql_is_rejected() -> None:
    with pytest.raises(SQLPolicyError, match="non-empty"):
        _validate("   ")


def test_non_string_sql_is_rejected() -> None:
    with pytest.raises(SQLPolicyError, match="non-empty"):
        validate_sql(  # type: ignore[arg-type]
            None,
            allowed_tables=ALLOWED,
            denied_functions=DENIED,
            max_rows=10,
        )


def test_overlong_sql_is_rejected() -> None:
    with pytest.raises(SQLPolicyError, match="character limit"):
        _validate("SELECT " + "1, " * 60_000 + "1")


def test_unparseable_sql_is_rejected() -> None:
    with pytest.raises(SQLPolicyError, match="could not be parsed"):
        _validate("SELECT FROM WHERE")
