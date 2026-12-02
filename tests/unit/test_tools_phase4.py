from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest

from app.agent.tools import fetch_url as fetch_module
from app.agent.tools.base import ToolContext
from app.agent.tools.catalog import static_tool_metadata, static_tool_specs
from app.agent.tools.create_ticket import CreateTicketArgs, CreateTicketTool
from app.agent.tools.factory import build_tools, build_web_search_provider
from app.agent.tools.fetch_url import FetchUrlTool
from app.agent.tools.web_search import (
    FakeWebSearchProvider,
    SearchResult,
    TavilyWebSearchProvider,
    WebSearchTool,
)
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
        run_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        tool_call_id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
        conversation_id=uuid.uuid4(),
        api_key_id=uuid.uuid4(),
        step_index=1,
        llm_call_id="call_abc",
    )


async def _passthrough(url: str, *, resolver: Any = None) -> str:
    return url


def _client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)


@pytest.fixture(autouse=True)
def _allow_local_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch_module, "validate_public_url", _passthrough)


# ---------------------------------------------------------------------------
# fetch_url
# ---------------------------------------------------------------------------


async def test_fetch_url_returns_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["user-agent"].startswith("agent-backend/")
        return httpx.Response(
            200, headers={"content-type": "text/plain; charset=utf-8"}, content=b"hello"
        )

    tool = FetchUrlTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"url": "https://example.com/"}, make_context())
    assert result.ok
    assert result.content == "hello"
    assert result.data == {"url": "https://example.com/", "content_type": "text/plain", "bytes": 5}


async def test_fetch_url_accepts_json_and_joins_redirects() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/final"})
        return httpx.Response(
            200, headers={"content-type": "application/json"}, content=b'{"ok": true}'
        )

    tool = FetchUrlTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"url": "https://example.com/start"}, make_context())
    assert result.ok
    assert result.content == '{"ok": true}'
    assert result.data["content_type"] == "application/json"
    assert seen == ["https://example.com/start", "https://example.com/final"]


async def test_fetch_url_rejects_disallowed_content_type() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"png")

    tool = FetchUrlTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"url": "https://example.com/x"}, make_context())
    assert not result.ok
    assert "not allowed" in result.content


async def test_fetch_url_reports_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, content=b"nope")

    tool = FetchUrlTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"url": "https://example.com/missing"}, make_context())
    assert not result.ok
    assert "HTTP 404" in result.content


async def test_fetch_url_rejects_redirect_without_location() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302)

    tool = FetchUrlTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"url": "https://example.com/"}, make_context())
    assert not result.ok
    assert "Location" in result.content


async def test_fetch_url_enforces_redirect_limit() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://example.com/loop"})

    tool = FetchUrlTool(client=_client(handler), settings=make_settings(fetch_url_max_redirects=1))
    result = await tool.run({"url": "https://example.com/loop"}, make_context())
    assert not result.ok
    assert "maximum of 1 redirects" in result.content


async def test_fetch_url_enforces_byte_limit() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"0123456789")

    tool = FetchUrlTool(client=_client(handler), settings=make_settings(fetch_url_max_bytes=5))
    result = await tool.run({"url": "https://example.com/"}, make_context())
    assert not result.ok
    assert "byte limit" in result.content


async def test_fetch_url_handles_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    tool = FetchUrlTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"url": "https://example.com/"}, make_context())
    assert not result.ok
    assert "timed out" in result.content


async def test_fetch_url_handles_transport_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    tool = FetchUrlTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"url": "https://example.com/"}, make_context())
    assert not result.ok
    assert "request failed" in result.content


async def test_fetch_url_handles_policy_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def reject(url: str, *, resolver: Any = None) -> str:
        from app.agent.guardrails.url_policy import URLPolicyError

        raise URLPolicyError("blocked")

    monkeypatch.setattr(fetch_module, "validate_public_url", reject)
    tool = FetchUrlTool(
        client=_client(lambda request: httpx.Response(200)), settings=make_settings()
    )
    result = await tool.run({"url": "http://127.0.0.1/"}, make_context())
    assert not result.ok
    assert "URL rejected by policy" in result.content


async def test_fetch_url_validates_every_redirect_hop(monkeypatch: pytest.MonkeyPatch) -> None:
    validated: list[str] = []

    async def record(url: str, *, resolver: Any = None) -> str:
        validated.append(url)
        return url

    monkeypatch.setattr(fetch_module, "validate_public_url", record)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/one":
            return httpx.Response(301, headers={"location": "https://example.com/two"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"ok")

    tool = FetchUrlTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"url": "https://example.com/one"}, make_context())
    assert result.ok
    assert validated == ["https://example.com/one", "https://example.com/two"]


async def test_fetch_url_replaces_invalid_utf8() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/plain; charset=utf-8"}, content=b"\xff\xfe"
        )

    tool = FetchUrlTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"url": "https://example.com/"}, make_context())
    assert result.ok
    assert "\ufffd" in result.content


async def test_fetch_url_falls_back_for_unknown_charset() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/plain; charset=not-a-real-charset"},
            content=b"hello",
        )

    tool = FetchUrlTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"url": "https://example.com/"}, make_context())
    assert result.ok
    assert result.content == "hello"


async def test_fetch_url_rejects_invalid_arguments() -> None:
    tool = FetchUrlTool(
        client=_client(lambda request: httpx.Response(200)), settings=make_settings()
    )
    result = await tool.run({"url": "", "extra": True}, make_context())
    assert not result.ok
    assert "Invalid fetch_url arguments" in result.content


# ---------------------------------------------------------------------------
# web_search
# ---------------------------------------------------------------------------


class RecordingProvider:
    def __init__(self, results: list[SearchResult]) -> None:
        self.results = results
        self.calls: list[tuple[str, int]] = []

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        self.calls.append((query, max_results))
        return self.results[:max_results]


class FailingProvider:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        raise self.error


async def test_fake_web_search_provider_is_deterministic() -> None:
    provider = FakeWebSearchProvider()
    first = await provider.search("async agents", 3)
    second = await provider.search("async agents", 3)
    assert [item.url for item in first] == [item.url for item in second]
    assert len(first) == 3
    assert "async+agents" in first[0].url


async def test_web_search_formats_results() -> None:
    provider = RecordingProvider([SearchResult("Title", "https://example.com/a", "Snippet text")])
    tool = WebSearchTool(provider=provider, settings=make_settings())
    result = await tool.run({"query": "  hello  "}, make_context())
    assert result.ok
    assert "1. Title" in result.content
    assert "https://example.com/a" in result.content
    assert "Snippet text" in result.content
    assert provider.calls == [("hello", 5)]


async def test_web_search_honours_result_limit() -> None:
    provider = RecordingProvider([SearchResult("T", "https://e.com", "S")])
    tool = WebSearchTool(provider=provider, settings=make_settings(web_search_max_results=2))
    await tool.run({"query": "x", "max_results": 10}, make_context())
    assert provider.calls == [("x", 2)]


async def test_web_search_returns_empty_message() -> None:
    tool = WebSearchTool(provider=RecordingProvider([]), settings=make_settings())
    result = await tool.run({"query": "nothing"}, make_context())
    assert result.ok
    assert result.content == "No results found."
    assert result.data == {"results": []}


async def test_web_search_handles_timeout_and_http_error() -> None:
    timeout_tool = WebSearchTool(
        provider=FailingProvider(httpx.ReadTimeout("slow")), settings=make_settings()
    )
    timeout_result = await timeout_tool.run({"query": "x"}, make_context())
    assert not timeout_result.ok
    assert "timed out" in timeout_result.content

    error_tool = WebSearchTool(
        provider=FailingProvider(httpx.ConnectError("boom")), settings=make_settings()
    )
    error_result = await error_tool.run({"query": "x"}, make_context())
    assert not error_result.ok
    assert "request failed" in error_result.content


async def test_web_search_rejects_invalid_arguments() -> None:
    tool = WebSearchTool(provider=RecordingProvider([]), settings=make_settings())
    result = await tool.run({"query": ""}, make_context())
    assert not result.ok
    assert "Invalid web_search arguments" in result.content


async def test_tavily_provider_parses_results() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "A", "url": "https://a.example", "content": "alpha"},
                    {"title": "", "url": "", "snippet": "beta"},
                    "not-a-dict",
                ]
            },
        )

    provider = TavilyWebSearchProvider(
        api_key="tvly-test",  # pragma: allowlist secret
        client=_client(handler),
        timeout_s=5.0,
    )
    results = await provider.search("query", 5)
    assert captured["payload"]["api_key"] == "tvly-test"  # pragma: allowlist secret
    assert captured["payload"]["max_results"] == 5
    assert [item.title for item in results] == ["A", "Untitled result"]
    assert results[1].snippet == "beta"


async def test_tavily_provider_raises_on_http_error() -> None:
    provider = TavilyWebSearchProvider(
        api_key="tvly-test",  # pragma: allowlist secret
        client=_client(lambda request: httpx.Response(500)),
        timeout_s=5.0,
    )
    with pytest.raises(httpx.HTTPStatusError):
        await provider.search("query", 1)


# ---------------------------------------------------------------------------
# create_ticket
# ---------------------------------------------------------------------------


async def test_create_ticket_sends_token_and_idempotency_key() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["token"] = request.headers["x-internal-token"]
        captured["idempotency"] = request.headers["idempotency-key"]
        captured["payload"] = json.loads(request.content)
        return httpx.Response(201, json={"id": "TKT-123", "status": "open"})

    tool = CreateTicketTool(client=_client(handler), settings=make_settings())
    context = make_context()
    result = await tool.run(
        {
            "subject": "  Printer on fire  ",
            "body": "  Please help  ",
            "priority": "high",
            "requester_email": "user@example.com",
        },
        context,
    )
    assert result.ok
    assert "TKT-123" in result.content
    assert captured["url"] == "http://localhost:8100/tickets"
    assert captured["token"] == "unit-test-token"
    assert captured["idempotency"] == f"{context.run_id}:{context.tool_call_id}"
    assert captured["payload"]["subject"] == "Printer on fire"
    assert captured["payload"]["body"] == "Please help"


async def test_create_ticket_defaults_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "TKT-9"})

    tool = CreateTicketTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"subject": "Hello"}, make_context())
    assert result.ok
    assert "status 'open'" in result.content


async def test_create_ticket_reports_service_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="backend exploded")

    tool = CreateTicketTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"subject": "Hello"}, make_context())
    assert not result.ok
    assert "HTTP 500" in result.content
    assert "backend exploded" in result.content


async def test_create_ticket_handles_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    tool = CreateTicketTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"subject": "Hello"}, make_context())
    assert not result.ok
    assert "timed out" in result.content


async def test_create_ticket_handles_transport_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    tool = CreateTicketTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"subject": "Hello"}, make_context())
    assert not result.ok
    assert "call failed" in result.content


async def test_create_ticket_handles_invalid_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not-json")

    tool = CreateTicketTool(client=_client(handler), settings=make_settings())
    result = await tool.run({"subject": "Hello"}, make_context())
    assert not result.ok
    assert "invalid JSON" in result.content


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"subject": ""},
        {"subject": 5},
        {"subject": "ok", "priority": "urgent"},
        {"subject": "ok", "requester_email": "not-an-email"},
        {"subject": "ok", "unknown": True},
    ],
)
async def test_create_ticket_rejects_invalid_arguments(arguments: dict[str, Any]) -> None:
    tool = CreateTicketTool(
        client=_client(lambda request: httpx.Response(200)), settings=make_settings()
    )
    result = await tool.run(arguments, make_context())
    assert not result.ok
    assert "Invalid create_ticket arguments" in result.content


def test_create_ticket_args_strip_and_default() -> None:
    args = CreateTicketArgs(subject="  hi  ", body="  body  ")
    assert args.subject == "hi"
    assert args.body == "body"
    assert args.priority == "medium"
    assert args.requester_email is None


# ---------------------------------------------------------------------------
# catalogue
# ---------------------------------------------------------------------------


def test_static_tool_metadata_is_sorted_and_typed() -> None:
    metadata = static_tool_metadata()
    assert [item.name for item in metadata] == [
        "create_ticket",
        "fetch_url",
        "sql_query",
        "web_search",
    ]
    risks = {item.name: item.risk for item in metadata}
    assert risks == {
        "create_ticket": "write",
        "fetch_url": "read",
        "sql_query": "read",
        "web_search": "read",
    }
    assert all(item.description and item.input_schema for item in metadata)


def test_static_tool_specs_match_metadata() -> None:
    specs = static_tool_specs()
    metadata = static_tool_metadata()
    assert [spec.name for spec in specs] == [item.name for item in metadata]
    assert [spec.input_schema for spec in specs] == [item.input_schema for item in metadata]


async def test_build_tools_registers_every_tool_and_closes() -> None:
    runtime = build_tools(make_settings())
    assert runtime.registry.names() == [
        "create_ticket",
        "fetch_url",
        "sql_query",
        "web_search",
    ]
    await runtime.aclose()


def test_build_web_search_provider_selects_implementation() -> None:
    fake_client = _client(lambda request: httpx.Response(200))
    fake = build_web_search_provider(make_settings(), fake_client)
    assert isinstance(fake, FakeWebSearchProvider)

    tavily_settings = make_settings(
        web_search_provider="tavily",
        tavily_api_key="tvly-unit",  # pragma: allowlist secret
    )
    tavily = build_web_search_provider(tavily_settings, fake_client)
    assert isinstance(tavily, TavilyWebSearchProvider)


def test_tavily_provider_requires_key() -> None:
    with pytest.raises(ValueError, match="TAVILY_API_KEY"):
        make_settings(web_search_provider="tavily")

    bypassed = make_settings().model_copy(
        update={"web_search_provider": "tavily", "tavily_api_key": None}
    )
    with pytest.raises(ValueError, match="TAVILY_API_KEY"):
        build_web_search_provider(bypassed, _client(lambda request: httpx.Response(200)))
