"""Approval listing, human decisions and expiry."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.events import EventType
from app.agent.state import ApprovalStatus, RunStatus, ToolCallStatus, assert_transition
from app.core.errors import Conflict, NotFound
from app.core.redaction import redact_text
from app.db.models.api_key import ApiKey
from app.db.models.approval import Approval
from app.db.models.run import Run
from app.db.models.run_event import RunEvent
from app.repositories.approvals import ApprovalRepository
from app.repositories.runs import RunRepository
from app.repositories.tool_calls import ToolCallRepository
from app.services.events import EventService
from app.services.queue import Enqueuer

_EXPIRED_MESSAGE = "The approval request expired before a human decision."


class ApprovalService:
    @staticmethod
    async def list_owned(
        session: AsyncSession,
        *,
        api_key: ApiKey,
        status: str | None,
        limit: int,
    ) -> list[Approval]:
        return await ApprovalRepository.list_owned(
            session, api_key_id=api_key.id, status=status, limit=limit
        )

    @staticmethod
    async def get_owned(
        session: AsyncSession, *, api_key: ApiKey, approval_id: uuid.UUID
    ) -> Approval:
        approval = await ApprovalRepository.get_owned(
            session, api_key_id=api_key.id, approval_id=approval_id
        )
        if approval is None:
            raise NotFound("Approval not found")
        return approval

    @staticmethod
    async def decide(
        session: AsyncSession,
        *,
        api_key: ApiKey,
        approval_id: uuid.UUID,
        decision: Literal["approve", "reject"],
        reason: str | None,
        redis: Redis,
        enqueuer: Enqueuer,
        now: datetime | None = None,
    ) -> tuple[Approval, Run, bool]:
        """Record a human decision and queue the run for resume.

        Repeating the same decision is idempotent: no new event is written and
        the original ``decided_at`` is preserved. A conflicting decision raises
        a typed conflict. If the run is still queued (for example because the
        first enqueue was lost) the resume job is enqueued again; duplicate
        jobs are harmless because execution is guarded by the run advisory lock
        and the durable tool-call ledger.
        """

        api_key_id = api_key.id
        approval = await ApprovalRepository.get_owned(
            session, api_key_id=api_key_id, approval_id=approval_id
        )
        if approval is None:
            raise NotFound("Approval not found")

        run = await RunRepository.get_owned_for_update(
            session, api_key_id=api_key_id, run_id=approval.run_id
        )
        if run is None:
            raise NotFound("Approval not found")
        locked = await ApprovalRepository.get_owned_for_update(
            session, api_key_id=api_key_id, approval_id=approval_id
        )
        if locked is None:
            raise NotFound("Approval not found")

        requested = (
            ApprovalStatus.APPROVED.value
            if decision == "approve"
            else ApprovalStatus.REJECTED.value
        )
        if locked.status == requested:
            enqueued = False
            if run.status == RunStatus.QUEUED.value:
                await enqueuer.enqueue("resume_run", run.id)
                enqueued = True
            return locked, run, enqueued
        if locked.status != ApprovalStatus.PENDING.value:
            raise Conflict(
                "Approval has already been decided",
                code="approval_already_decided",
                details={"status": locked.status},
            )

        decided_at = now or datetime.now(UTC)
        if locked.expires_at <= decided_at:
            locked.status = ApprovalStatus.EXPIRED.value
            locked.decided_at = decided_at
            await session.commit()
            raise Conflict(_EXPIRED_MESSAGE, code="approval_expired")

        if run.status != RunStatus.WAITING_APPROVAL.value:
            raise Conflict(
                "The run is not waiting for approval",
                code="run_not_waiting_approval",
                details={"status": run.status},
            )

        assert_transition(RunStatus.WAITING_APPROVAL, RunStatus.QUEUED)
        tool_call = await ToolCallRepository.get(session, locked.tool_call_id)
        locked.status = requested
        locked.decided_at = decided_at
        locked.decided_by_api_key_id = api_key_id
        locked.reason = reason
        if tool_call is not None:
            tool_call.status = (
                ToolCallStatus.APPROVED.value
                if requested == ApprovalStatus.APPROVED.value
                else ToolCallStatus.REJECTED.value
            )
        run.status = RunStatus.QUEUED.value
        event = await EventService.append(
            session,
            run_id=run.id,
            event_type=EventType.APPROVAL_DECIDED,
            payload={
                "approval_id": str(locked.id),
                "tool_call_id": str(locked.tool_call_id),
                "tool": tool_call.tool_name if tool_call is not None else None,
                "decision": requested,
                "reason": reason,
            },
        )
        await session.commit()
        await session.refresh(locked)
        await session.refresh(run)
        await EventService.publish(redis, run.id, [event])
        await enqueuer.enqueue("resume_run", run.id)
        return locked, run, True

    @staticmethod
    async def expire_due(
        session: AsyncSession,
        *,
        redis: Redis,
        now: datetime | None = None,
        limit: int = 100,
    ) -> int:
        """Expire due approvals and fail runs that have no live approval left."""

        expired_at = now or datetime.now(UTC)
        candidates = await ApprovalRepository.list_expired(session, now=expired_at, limit=limit)
        events: list[RunEvent] = []
        expired = 0
        for candidate in candidates:
            run = await RunRepository.get_for_update(session, candidate.run_id)
            approval = await ApprovalRepository.get_for_update(session, approval_id=candidate.id)
            if (
                approval is None
                or approval.status != ApprovalStatus.PENDING.value
                or approval.expires_at > expired_at
            ):
                continue
            approval.status = ApprovalStatus.EXPIRED.value
            approval.decided_at = expired_at
            expired += 1

            if run is None or run.status != RunStatus.WAITING_APPROVAL.value:
                continue
            approvals = await ApprovalRepository.list_for_run(session, run_id=run.id)
            still_live = any(
                item.status == ApprovalStatus.PENDING.value and item.expires_at > expired_at
                for item in approvals
            )
            if still_live:
                continue
            assert_transition(RunStatus.WAITING_APPROVAL, RunStatus.FAILED)
            run.status = RunStatus.FAILED.value
            run.error = redact_text(_EXPIRED_MESSAGE)
            run.finished_at = expired_at
            events.append(
                await EventService.append(
                    session,
                    run_id=run.id,
                    event_type=EventType.RUN_FAILED,
                    payload={"error": "approval_expired", "message": run.error},
                )
            )

        if expired:
            await session.commit()
        if events:
            for run_id in {event.run_id for event in events}:
                await EventService.publish(
                    redis, run_id, [event for event in events if event.run_id == run_id]
                )
        return expired


__all__ = ["ApprovalService"]
