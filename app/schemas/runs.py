"""Run and event API schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RunCreate(BaseModel):
    input: str = Field(description="Natural-language task for the agent")
    max_steps: int | None = Field(default=None, ge=1)
    token_budget: int | None = Field(default=None, ge=1)
    model: str | None = Field(default=None, max_length=120)


class RunCreated(BaseModel):
    run_id: uuid.UUID
    status: str


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    status: str
    input: str
    result: dict[str, Any] | None
    error: str | None
    model: str
    max_steps: int
    token_budget: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    cancel_requested: bool


class RunEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    seq: int
    type: str
    payload: dict[str, Any]
    created_at: datetime


class RunEventPage(BaseModel):
    items: list[RunEventOut]
    next_after_seq: int | None = None


class CancelResult(BaseModel):
    run_id: uuid.UUID
    status: str
    cancel_requested: bool
