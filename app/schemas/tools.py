"""Tool discovery schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ToolInfo(BaseModel):
    name: str
    description: str
    risk: Literal["read", "write"]
    input_schema: dict[str, Any]


class ToolList(BaseModel):
    items: list[ToolInfo] = Field(default_factory=list)


__all__ = ["ToolInfo", "ToolList"]
