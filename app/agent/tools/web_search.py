"""Web search tool with a deterministic fake provider and a Tavily provider."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote_plus

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent.tools.base import Risk, ToolContext, ToolResult
from app.core.config import Settings

_DESCRIPTION = (
    "Search the public web for a query. Returns a small ranked list of titles, "
    "URLs and snippets. The fake provider is used unless TAVILY is configured."
)


@dataclass(slots=True)
class SearchResult:
    title: str
    url: str
    snippet: str


class WebSearchProvider(Protocol):
    async def search(self, query: str, max_results: int) -> list[SearchResult]: ...


class FakeWebSearchProvider:
    """Deterministic results so demos and tests never need the network."""

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        slug = quote_plus(query.strip())[:80] or "query"
        templates = [
            (
                f"{query.strip().title()} — overview",
                f"https://example.com/search/{slug}",
                f"A concise overview of {query.strip()} assembled by the fake search provider.",
            ),
            (
                f"Reference notes for {query.strip()}",
                f"https://example.org/reference/{slug}",
                "Reference material with definitions, examples and caveats.",
            ),
            (
                f"Recent discussion: {query.strip()}",
                f"https://example.net/discussion/{slug}",
                "A discussion thread summarising practical experiences and trade-offs.",
            ),
        ]
        return [
            SearchResult(title=title, url=url, snippet=snippet)
            for title, url, snippet in templates[:max_results]
        ]


class TavilyWebSearchProvider:
    def __init__(self, *, api_key: str, client: httpx.AsyncClient, timeout_s: float) -> None:
        self._api_key = api_key
        self._client = client
        self._timeout_s = timeout_s

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        response = await self._client.post(
            "https://api.tavily.com/search",
            json={
                "api_key": self._api_key,
                "query": query,
                "max_results": max_results,
                "include_answer": False,
                "search_depth": "basic",
            },
            timeout=self._timeout_s,
        )
        response.raise_for_status()
        payload = response.json()
        raw_results = payload.get("results", [])
        results: list[SearchResult] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            results.append(
                SearchResult(
                    title=str(item.get("title") or "Untitled result"),
                    url=str(item.get("url") or ""),
                    snippet=str(item.get("content") or item.get("snippet") or ""),
                )
            )
        return results[:max_results]


class WebSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    max_results: int | None = Field(default=None, ge=1, le=20)


class WebSearchTool:
    name = "web_search"
    description = _DESCRIPTION
    risk: Risk = "read"
    input_schema: dict[str, Any] = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to search for."},
            "max_results": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20,
                "description": "Optional cap on returned results.",
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    def __init__(self, *, provider: WebSearchProvider, settings: Settings) -> None:
        self._provider = provider
        self._settings = settings

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        try:
            args = WebSearchArgs.model_validate(arguments)
        except ValidationError as exc:
            return ToolResult.failure(f"Invalid web_search arguments: {exc.errors()}")
        requested = args.max_results or self._settings.web_search_max_results
        limit = min(requested, self._settings.web_search_max_results)
        try:
            results = await self._provider.search(args.query.strip(), limit)
        except httpx.TimeoutException:
            return ToolResult.failure("The web search request timed out.")
        except httpx.HTTPError as exc:
            return ToolResult.failure(f"The web search request failed: {type(exc).__name__}")
        if not results:
            return ToolResult.success("No results found.", data={"results": []})
        lines: list[str] = []
        for index, result in enumerate(results, start=1):
            lines.append(f"{index}. {result.title}")
            if result.url:
                lines.append(f"   {result.url}")
            if result.snippet:
                lines.append(f"   {result.snippet}")
        return ToolResult.success(
            "\n".join(lines),
            data={
                "results": [
                    {"title": item.title, "url": item.url, "snippet": item.snippet}
                    for item in results
                ]
            },
        )


__all__ = [
    "FakeWebSearchProvider",
    "SearchResult",
    "TavilyWebSearchProvider",
    "WebSearchArgs",
    "WebSearchProvider",
    "WebSearchTool",
]
