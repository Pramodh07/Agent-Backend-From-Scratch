"""Construction of the default tool registry and its resources."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx

from app.agent.tools.catalog import static_tool_specs
from app.agent.tools.create_ticket import CreateTicketTool
from app.agent.tools.fetch_url import FetchUrlTool
from app.agent.tools.registry import ToolRegistry
from app.agent.tools.sql_query import SqlQueryTool
from app.agent.tools.web_search import (
    FakeWebSearchProvider,
    TavilyWebSearchProvider,
    WebSearchProvider,
    WebSearchTool,
)
from app.core.config import Settings
from app.db.session import create_engine


@dataclass(slots=True)
class ToolRuntime:
    registry: ToolRegistry
    _closers: list[Callable[[], Awaitable[None]]] = field(default_factory=list)

    async def aclose(self) -> None:
        while self._closers:
            closer = self._closers.pop()
            await closer()


def build_web_search_provider(settings: Settings, client: httpx.AsyncClient) -> WebSearchProvider:
    if settings.web_search_provider == "tavily":
        api_key = settings.tavily_api_key
        if api_key is None:
            raise ValueError("TAVILY_API_KEY is required when WEB_SEARCH_PROVIDER=tavily")
        return TavilyWebSearchProvider(
            api_key=api_key.get_secret_value(),
            client=client,
            timeout_s=settings.fetch_url_timeout_s,
        )
    return FakeWebSearchProvider()


def build_tools(settings: Settings) -> ToolRuntime:
    analytics_engine = create_engine(settings.sample_database_url, pool_size=5, max_overflow=5)
    client = httpx.AsyncClient(follow_redirects=False)
    provider = build_web_search_provider(settings, client)
    registry = ToolRegistry(
        [
            SqlQueryTool(engine=analytics_engine, settings=settings),
            FetchUrlTool(client=client, settings=settings),
            WebSearchTool(provider=provider, settings=settings),
            CreateTicketTool(client=client, settings=settings),
        ]
    )

    async def close() -> None:
        await client.aclose()
        await analytics_engine.dispose()

    return ToolRuntime(registry=registry, _closers=[close])


__all__ = ["ToolRuntime", "build_tools", "build_web_search_provider", "static_tool_specs"]
