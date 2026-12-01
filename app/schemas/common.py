"""Shared request/response schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    code: str
    message: str
    request_id: str
    details: dict[str, Any] | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorDetail


class HealthCheck(BaseModel):
    status: Literal["ok", "unavailable"]
    checks: dict[str, str] = Field(default_factory=dict)


class WhoAmI(BaseModel):
    id: uuid.UUID
    name: str
    prefix: str
    created_at: datetime


class Page(BaseModel):
    next_cursor: str | None = None
