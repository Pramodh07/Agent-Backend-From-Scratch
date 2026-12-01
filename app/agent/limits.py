"""Run limits: advisory locking, cost accounting and budget checks."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import ModelPrice
from app.db.models.run import Run

_MICRO_USD = Decimal("0.000001")
_TOKENS_PER_MILLION = Decimal(1_000_000)


def lock_key(run_id: uuid.UUID) -> int:
    """Map a run UUID to a stable signed 64-bit advisory-lock key."""

    return int.from_bytes(run_id.bytes[:8], byteorder="big", signed=True)


@asynccontextmanager
async def advisory_lock(engine: AsyncEngine, key: int) -> AsyncIterator[bool]:
    """Try to take a session-level Postgres advisory lock.

    The lock connection stays checked out for the whole execution. Committing
    after acquisition ends the transaction so no long-lived snapshot is held,
    while the session-level lock remains attached to the connection.
    """

    async with engine.connect() as connection:
        acquired = bool(
            (
                await connection.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})
            ).scalar_one()
        )
        await connection.commit()
        try:
            yield acquired
        finally:
            if acquired:
                await connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                await connection.commit()


def compute_cost(input_tokens: int, output_tokens: int, price: ModelPrice) -> Decimal:
    """Convert token usage to USD with NUMERIC(12,6) precision."""

    raw = (
        Decimal(max(input_tokens, 0)) * Decimal(str(price.input_per_mtok))
        + Decimal(max(output_tokens, 0)) * Decimal(str(price.output_per_mtok))
    ) / _TOKENS_PER_MILLION
    return raw.quantize(_MICRO_USD, rounding=ROUND_HALF_UP)


def usage_totals(run: Run) -> int:
    return run.tokens_in + run.tokens_out


def budget_exhausted(run: Run) -> bool:
    return usage_totals(run) >= run.token_budget
