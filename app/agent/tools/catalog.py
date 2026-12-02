"""Static tool metadata used for discovery and metrics without opening resources."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.agent.llm.base import ToolSpec
from app.agent.tools.base import Risk
from app.agent.tools.create_ticket import CreateTicketTool
from app.agent.tools.fetch_url import FetchUrlTool
from app.agent.tools.sql_query import SqlQueryTool
from app.agent.tools.web_search import WebSearchTool


@dataclass(frozen=True, slots=True)
class ToolMetadata:
    name: str
    description: str
    risk: Risk
    input_schema: dict[str, Any]


_TOOLS = (SqlQueryTool, FetchUrlTool, WebSearchTool, CreateTicketTool)


def static_tool_metadata() -> list[ToolMetadata]:
    metadata = [
        ToolMetadata(
            name=tool.name,
            description=tool.description,
            risk=tool.risk,
            input_schema=tool.input_schema,
        )
        for tool in _TOOLS
    ]
    return sorted(metadata, key=lambda item: item.name)


def static_tool_specs() -> list[ToolSpec]:
    return [
        ToolSpec(name=item.name, description=item.description, input_schema=item.input_schema)
        for item in static_tool_metadata()
    ]


__all__ = ["ToolMetadata", "static_tool_metadata", "static_tool_specs"]
