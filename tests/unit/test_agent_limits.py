from __future__ import annotations

import uuid
from decimal import Decimal

from app.agent.limits import budget_exhausted, compute_cost, lock_key, usage_totals
from app.core.config import ModelPrice
from app.db.models.run import Run


def _run(*, tokens_in: int, tokens_out: int, budget: int) -> Run:
    return Run(
        conversation_id=uuid.uuid4(),
        api_key_id=uuid.uuid4(),
        input="x",
        model="m",
        max_steps=1,
        token_budget=budget,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
    )


def test_compute_cost_uses_per_million_pricing() -> None:
    price = ModelPrice(input_per_mtok=0.15, output_per_mtok=0.60)
    assert compute_cost(0, 0, price) == Decimal("0.000000")
    assert compute_cost(1_000_000, 0, price) == Decimal("0.150000")
    assert compute_cost(0, 1_000_000, price) == Decimal("0.600000")
    assert compute_cost(1000, 500, price) == Decimal("0.000450")


def test_compute_cost_rounds_to_six_places_and_clamps_negative_input() -> None:
    price = ModelPrice(input_per_mtok=3.0, output_per_mtok=15.0)
    assert compute_cost(-5, 1, price) == Decimal("0.000015")
    tiny = compute_cost(1, 1, ModelPrice(input_per_mtok=0.1, output_per_mtok=0.1))
    assert tiny == Decimal("0.000000")


def test_budget_helpers() -> None:
    run = _run(tokens_in=10, tokens_out=5, budget=15)
    assert usage_totals(run) == 15
    assert budget_exhausted(run)
    run.token_budget = 16
    assert not budget_exhausted(run)


def test_lock_key_is_stable_and_signed_64_bit() -> None:
    run_id = uuid.UUID("12345678-1234-5678-1234-567812345678")
    key = lock_key(run_id)
    assert key == lock_key(run_id)
    assert -(2**63) <= key < 2**63
