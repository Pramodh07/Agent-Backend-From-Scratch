"""Tool call data access."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.tool_call import ToolCall


class ToolCallRepository:
    @staticmethod
    async def create(
        session: AsyncSession,
        *,
        run_id: uuid.UUID,
        step_index: int,
        tool_name: str,
        arguments: dict[str, Any],
        idempotency_key: str,
        status: str,
    ) -> ToolCall:
        tool_call = ToolCall(
            run_id=run_id,
            step_index=step_index,
            tool_name=tool_name,
            arguments=arguments,
            idempotency_key=idempotency_key,
            status=status,
        )
        session.add(tool_call)
        await session.flush()
        await session.refresh(tool_call)
        return tool_call

    @staticmethod
    async def get(session: AsyncSession, tool_call_id: uuid.UUID) -> ToolCall | None:
        return await session.get(ToolCall, tool_call_id)

    @staticmethod
    async def get_by_key(session: AsyncSession, idempotency_key: str) -> ToolCall | None:
        result = await session.execute(
            select(ToolCall).where(ToolCall.idempotency_key == idempotency_key)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def list_for_run(session: AsyncSession, *, run_id: uuid.UUID) -> list[ToolCall]:
        result = await session.execute(
            select(ToolCall)
            .where(ToolCall.run_id == run_id)
            .order_by(ToolCall.step_index.asc(), ToolCall.started_at.asc().nulls_first())
        )
        return list(result.scalars().all())

    @staticmethod
    async def list_pending_for_run(session: AsyncSession, *, run_id: uuid.UUID) -> list[ToolCall]:
        result = await session.execute(
            select(ToolCall)
            .where(
                ToolCall.run_id == run_id,
                ToolCall.status.in_(["pending", "awaiting_approval", "approved", "rejected"]),
            )
            .order_by(ToolCall.step_index.asc(), ToolCall.id.asc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def list_for_step(
        session: AsyncSession, *, run_id: uuid.UUID, step_index: int
    ) -> list[ToolCall]:
        result = await session.execute(
            select(ToolCall)
            .where(ToolCall.run_id == run_id, ToolCall.step_index == step_index)
            .order_by(ToolCall.started_at.asc().nulls_first())
        )
        return list(result.scalars().all())
