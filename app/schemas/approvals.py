"""Approval API schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    tool_call_id: uuid.UUID
    status: str
    reason: str | None
    requested_at: datetime
    decided_at: datetime | None
    expires_at: datetime


class ApprovalList(BaseModel):
    items: list[ApprovalOut]


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=2000)


class ApprovalDecisionResult(BaseModel):
    approval: ApprovalOut
    run_status: str
    enqueued: bool
