"""Read-only tool discovery endpoint."""

from __future__ import annotations

from fastapi import APIRouter

from app.agent.tools.catalog import static_tool_metadata
from app.api.deps import ApiKeyDep
from app.schemas.tools import ToolInfo, ToolList

router = APIRouter(prefix="/v1/tools", tags=["tools"])


@router.get("", response_model=ToolList)
async def list_tools(_api_key: ApiKeyDep) -> ToolList:
    return ToolList(
        items=[
            ToolInfo(
                name=item.name,
                description=item.description,
                risk=item.risk,
                input_schema=item.input_schema,
            )
            for item in static_tool_metadata()
        ]
    )
