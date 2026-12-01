"""Run data access."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.run import Run


class RunRepository:
    @staticmethod
    async def create(
        session: AsyncSession,
        *,
        conversation_id: uuid.UUID,
        api_key_id: uuid.UUID,
        input_text: str,
        model: str,
        max_steps: int,
        token_budget: int,
        idempotency_key: str | None,
        request_hash: str | None,
    ) -> Run:
        run = Run(
            conversation_id=conversation_id,
            api_key_id=api_key_id,
            status="queued",
            input=input_text,
            model=model,
            max_steps=max_steps,
            token_budget=token_budget,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        session.add(run)
        await session.flush()
        await session.refresh(run)
        return run

    @staticmethod
    async def get(session: AsyncSession, run_id: uuid.UUID) -> Run | None:
        return await session.get(Run, run_id)

    @staticmethod
    async def get_owned(
        session: AsyncSession, *, api_key_id: uuid.UUID, run_id: uuid.UUID
    ) -> Run | None:
        result = await session.execute(
            select(Run).where(Run.id == run_id, Run.api_key_id == api_key_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_owned_for_update(
        session: AsyncSession, *, api_key_id: uuid.UUID, run_id: uuid.UUID
    ) -> Run | None:
        result = await session.execute(
            select(Run).where(Run.id == run_id, Run.api_key_id == api_key_id).with_for_update()
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_for_update(session: AsyncSession, run_id: uuid.UUID) -> Run | None:
        result = await session.execute(select(Run).where(Run.id == run_id).with_for_update())
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_idempotency(
        session: AsyncSession, *, api_key_id: uuid.UUID, idempotency_key: str
    ) -> Run | None:
        result = await session.execute(
            select(Run).where(
                Run.api_key_id == api_key_id,
                Run.idempotency_key == idempotency_key,
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def add_usage(
        session: AsyncSession,
        run: Run,
        *,
        tokens_in: int,
        tokens_out: int,
        cost_usd: Decimal,
    ) -> None:
        run.tokens_in += tokens_in
        run.tokens_out += tokens_out
        run.cost_usd += cost_usd
        await session.flush()

    @staticmethod
    def result_payload(run: Run) -> dict[str, Any] | None:
        return run.result
