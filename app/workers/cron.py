"""Scheduled maintenance jobs run by the ARQ worker."""

from __future__ import annotations

from typing import Any

from app.core.logging import get_logger
from app.services.approvals import ApprovalService

_log = get_logger(__name__)


async def expire_approvals(ctx: dict[str, Any]) -> None:
    """Expire overdue approvals and fail runs that can no longer proceed."""

    session_factory = ctx["session_factory"]
    redis = ctx["redis"]
    async with session_factory() as session:
        expired = await ApprovalService.expire_due(session, redis=redis)
    if expired:
        _log.info("approvals.expired", count=expired)


__all__ = ["expire_approvals"]
