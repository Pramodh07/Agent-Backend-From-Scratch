from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest

from app.agent.tools.base import ToolContext
from app.agent.tools.create_ticket import CreateTicketTool
from app.agent.tools.sql_query import SqlQueryTool
from mock_internal_api.main import create_app as create_ticketing_app
from tests.integration.helpers import auth_header, create_tenant_key

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _session_storage(engine, redis_client) -> None:
    """Initialise session-scoped storage before the DB-isolation fixture runs.

    The isolation fixture asks for these by name at runtime; declaring them as
    dependencies here keeps fixture setup inside the session event loop.
    """


def _context() -> ToolContext:
    return ToolContext(
        run_id=uuid.uuid4(),
        tool_call_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        api_key_id=uuid.uuid4(),
        step_index=0,
        llm_call_id="call_1",
    )


async def test_sql_query_tool_reads_seed_data_and_caps_rows(sample_engine, test_settings) -> None:
    engine, url = sample_engine
    settings = test_settings.model_copy(update={"sample_database_url": url, "sql_max_rows": 2})
    tool = SqlQueryTool(engine=engine, settings=settings)

    first = await tool.run({"sql": "SELECT name FROM customers ORDER BY id"}, _context())
    assert first.ok
    assert first.data == {"row_count": 2, "columns": ["name"]}
    names = [row["name"] for row in json.loads(first.content)]
    assert names == ["Ada Lovelace", "Grace Hopper"]

    capped = await tool.run({"sql": "SELECT id FROM orders ORDER BY id"}, _context())
    assert capped.ok
    assert capped.data["row_count"] == 2


async def test_sql_query_tool_allows_joins_and_aggregates(sample_engine, test_settings) -> None:
    engine, url = sample_engine
    settings = test_settings.model_copy(update={"sample_database_url": url})
    tool = SqlQueryTool(engine=engine, settings=settings)

    result = await tool.run(
        {
            "sql": (
                "SELECT c.country, COUNT(*) AS orders "
                "FROM customers c JOIN orders o ON o.customer_id = c.id "
                "GROUP BY c.country ORDER BY orders DESC"
            )
        },
        _context(),
    )
    assert result.ok
    assert result.data["columns"] == ["country", "orders"]
    assert result.data["row_count"] >= 1


async def test_sql_query_tool_rejects_writes_before_touching_database(
    sample_engine, test_settings
) -> None:
    engine, url = sample_engine
    settings = test_settings.model_copy(update={"sample_database_url": url})
    tool = SqlQueryTool(engine=engine, settings=settings)

    rejected = await tool.run({"sql": "DROP TABLE customers"}, _context())
    assert not rejected.ok
    assert "rejected by policy" in rejected.content

    still_there = await tool.run({"sql": "SELECT COUNT(*) AS n FROM customers"}, _context())
    assert still_there.ok
    assert json.loads(still_there.content)[0]["n"] == 5


async def test_sql_query_tool_reports_database_errors(sample_engine, test_settings) -> None:
    engine, url = sample_engine
    settings = test_settings.model_copy(update={"sample_database_url": url})
    tool = SqlQueryTool(engine=engine, settings=settings)

    result = await tool.run({"sql": "SELECT * FROM customers WHERE nope = 1"}, _context())
    assert not result.ok
    assert "SQL execution failed" in result.content


async def test_create_ticket_tool_is_idempotent_against_mock_service(
    test_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "INTERNAL_SERVICE_TOKEN", test_settings.internal_service_token.get_secret_value()
    )
    ticketing_app = create_ticketing_app()
    transport = httpx.ASGITransport(app=ticketing_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://internal") as client:
        tool = CreateTicketTool(client=client, settings=test_settings)
        context = _context()
        arguments: dict[str, Any] = {
            "subject": "Production is down",
            "body": "Everything is on fire",
            "priority": "high",
        }

        first = await tool.run(arguments, context)
        second = await tool.run(arguments, context)

        assert first.ok and second.ok
        first_payload = first.data
        second_payload = second.data
        assert first_payload["id"] == second_payload["id"]
        assert first_payload["status"] == "open"

        listing = await client.get(
            "/tickets",
            headers={"X-Internal-Token": test_settings.internal_service_token.get_secret_value()},
        )
        assert listing.status_code == 200
        assert len(listing.json()) == 1


async def test_create_ticket_tool_rejects_invalid_service_token(
    test_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "a-different-token")
    ticketing_app = create_ticketing_app()
    transport = httpx.ASGITransport(app=ticketing_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://internal") as client:
        tool = CreateTicketTool(client=client, settings=test_settings)
        result = await tool.run({"subject": "No auth"}, _context())
        assert not result.ok
        assert "HTTP 401" in result.content


async def test_tools_endpoint_lists_catalog(client, session_factory) -> None:
    key, _ = await create_tenant_key(session_factory)
    response = await client.get("/v1/tools", headers=auth_header(key))
    assert response.status_code == 200
    body = response.json()
    by_name = {item["name"]: item for item in body["items"]}
    assert set(by_name) == {"create_ticket", "fetch_url", "sql_query", "web_search"}
    assert by_name["create_ticket"]["risk"] == "write"
    assert by_name["sql_query"]["risk"] == "read"
    assert by_name["fetch_url"]["input_schema"]["required"] == ["url"]


async def test_tools_endpoint_requires_authentication(client) -> None:
    response = await client.get("/v1/tools")
    assert response.status_code == 401
