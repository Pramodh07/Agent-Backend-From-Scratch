"""Approval data access."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.approval import Approval
from app.db.models.run import Run


class ApprovalRepository:
    @staticmethod
    async def create(
        session: AsyncSession,
        *,
        run_id: uuid.UUID,
        tool_call_id: uuid.UUID,
        expires_at: datetime,
    ) -> Approval:
        approval = Approval(
            run_id=run_id,
            tool_call_id=tool_call_id,
            status="pending",
            expires_at=expires_at,
        )
        session.add(approval)
        await session.flush()
        await session.refresh(approval)
        return approval

    @staticmethod
    async def get(session: AsyncSession, approval_id: uuid.UUID) -> Approval | None:
        return await session.get(Approval, approval_id)

    @staticmethod
    async def get_owned(
        session: AsyncSession, *, api_key_id: uuid.UUID, approval_id: uuid.UUID
    ) -> Approval | None:
        result = await session.execute(
            select(Approval)
            .join(Run, Run.id == Approval.run_id)
            .where(Approval.id == approval_id, Run.api_key_id == api_key_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_owned_for_update(
        session: AsyncSession, *, api_key_id: uuid.UUID, approval_id: uuid.UUID
    ) -> Approval | None:
        result = await session.execute(
            select(Approval)
            .join(Run, Run.id == Approval.run_id)
            .where(Approval.id == approval_id, Run.api_key_id == api_key_id)
            .with_for_update(of=Approval)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_for_update(session: AsyncSession, *, approval_id: uuid.UUID) -> Approval | None:
        result = await session.execute(
            select(Approval)
            .where(Approval.id == approval_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_for_tool_call(
        session: AsyncSession, *, tool_call_id: uuid.UUID
    ) -> Approval | None:
        result = await session.execute(
            select(Approval).where(Approval.tool_call_id == tool_call_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def list_owned(
        session: AsyncSession,
        *,
        api_key_id: uuid.UUID,
        status: str | None = None,
        limit: int = 100,
    ) -> list[Approval]:
        statement = (
            select(Approval)
            .join(Run, Run.id == Approval.run_id)
            .where(Run.api_key_id == api_key_id)
            .order_by(Approval.requested_at.asc(), Approval.id.asc())
            .limit(limit)
        )
        if status is not None:
            statement = statement.where(Approval.status == status)
        result = await session.execute(statement)
        return list(result.scalars().all())

    @staticmethod
    async def list_expired(
        session: AsyncSession, *, now: datetime, limit: int = 100
    ) -> list[Approval]:
        result = await session.execute(
            select(Approval)
            .where(Approval.status == "pending", Approval.expires_at <= now)
            .order_by(Approval.expires_at.asc(), Approval.id.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    @staticmethod
    async def list_for_run(session: AsyncSession, *, run_id: uuid.UUID) -> list[Approval]:
        result = await session.execute(
            select(Approval)
            .where(Approval.run_id == run_id)
            .order_by(Approval.requested_at.asc(), Approval.id.asc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def decide(
        session: AsyncSession,
        approval: Approval,
        *,
        approve: bool,
        api_key_id: uuid.UUID,
        reason: str | None,
        now: datetime,
    ) -> None:
        approval.status = "approved" if approve else "rejected"
        approval.decided_at = now
        approval.decided_by_api_key_id = api_key_id
        approval.reason = reason
        await session.flush()

    @staticmethod
    async def expire_for_run(session: AsyncSession, *, run_id: uuid.UUID, now: datetime) -> None:
        await session.execute(
            update(Approval)
            .where(Approval.run_id == run_id, Approval.status == "pending")
            .values(status="expired", decided_at=now)
        )
