"""Append-only event log access with per-run sequence allocation."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.run import Run
from app.db.models.run_event import RunEvent


class RunEventRepository:
    @staticmethod
    async def append(
        session: AsyncSession,
        *,
        run_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
    ) -> RunEvent:
        # Locking the run row makes max(seq)+1 allocation safe under concurrent
        # API actions (e.g. cancel) and the executor. The lock is held only for
        # the duration of this short transaction.
        await session.execute(select(Run.id).where(Run.id == run_id).with_for_update())
        seq = (
            await session.execute(
                select(func.coalesce(func.max(RunEvent.seq), 0) + 1).where(
                    RunEvent.run_id == run_id
                )
            )
        ).scalar_one()
        event = RunEvent(run_id=run_id, seq=seq, type=str(event_type), payload=payload)
        session.add(event)
        await session.flush()
        await session.refresh(event)
        return event

    @staticmethod
    async def list_after(
        session: AsyncSession, *, run_id: uuid.UUID, after_seq: int, limit: int
    ) -> list[RunEvent]:
        result = await session.execute(
            select(RunEvent)
            .where(RunEvent.run_id == run_id, RunEvent.seq > after_seq)
            .order_by(RunEvent.seq.asc())
            .limit(limit + 1)
        )
        return list(result.scalars().all())

    @staticmethod
    async def list_all(session: AsyncSession, *, run_id: uuid.UUID) -> list[RunEvent]:
        result = await session.execute(
            select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.seq.asc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def max_seq(session: AsyncSession, *, run_id: uuid.UUID) -> int:
        value = (
            await session.execute(
                select(func.coalesce(func.max(RunEvent.seq), 0)).where(RunEvent.run_id == run_id)
            )
        ).scalar_one()
        return int(value)

    @staticmethod
    async def count_type(session: AsyncSession, *, run_id: uuid.UUID, event_type: str) -> int:
        value = (
            await session.execute(
                select(func.count())
                .select_from(RunEvent)
                .where(RunEvent.run_id == run_id, RunEvent.type == event_type)
            )
        ).scalar_one()
        return int(value)
