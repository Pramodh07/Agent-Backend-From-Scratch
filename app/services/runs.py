"""Run creation, reads, cancellation and idempotent submission."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.events import EventType
from app.agent.guardrails.input import sanitize_input
from app.agent.guardrails.tool_output import scan_for_injection
from app.agent.state import RunStatus, assert_transition, is_terminal
from app.core.config import Settings
from app.core.errors import BadRequest, Conflict, NotFound
from app.core.metrics import GUARDRAIL_TRIGGERS_TOTAL
from app.db.models.api_key import ApiKey
from app.db.models.run import Run
from app.db.models.run_event import RunEvent
from app.repositories.approvals import ApprovalRepository
from app.repositories.conversations import ConversationRepository
from app.repositories.run_events import RunEventRepository
from app.repositories.runs import RunRepository
from app.schemas.runs import RunCreate
from app.services.conversations import ConversationService
from app.services.events import EventService
from app.services.idempotency import canonical_request_hash
from app.services.queue import Enqueuer


class RunService:
    @staticmethod
    async def create(
        session: AsyncSession,
        *,
        api_key: ApiKey,
        conversation_id: uuid.UUID,
        body: RunCreate,
        idempotency_key: str | None,
        settings: Settings,
        redis: Redis,
        enqueuer: Enqueuer,
    ) -> Run:
        input_text = sanitize_input(body.input, settings.max_input_chars)
        max_steps = body.max_steps or settings.max_steps_default
        if max_steps > settings.max_steps_hard_cap:
            raise BadRequest(
                f"max_steps cannot exceed {settings.max_steps_hard_cap}",
                code="max_steps_too_large",
            )
        token_budget = body.token_budget or settings.token_budget_default
        model = body.model or settings.llm_model
        # Read the primary key once: a rollback below expires ORM attributes, and
        # accessing them again would trigger implicit IO outside the async greenlet.
        api_key_id = api_key.id
        request_hash = canonical_request_hash(
            conversation_id=conversation_id,
            input_text=input_text,
            max_steps=max_steps,
            token_budget=token_budget,
            model=model,
        )

        if idempotency_key:
            existing = await RunRepository.get_by_idempotency(
                session, api_key_id=api_key_id, idempotency_key=idempotency_key
            )
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise Conflict(
                        "Idempotency-Key was reused with a different request body",
                        code="idempotency_conflict",
                    )
                return existing

        await ConversationService.ensure_owned(
            session, api_key=api_key, conversation_id=conversation_id
        )
        try:
            run = await RunRepository.create(
                session,
                conversation_id=conversation_id,
                api_key_id=api_key_id,
                input_text=input_text,
                model=model,
                max_steps=max_steps,
                token_budget=token_budget,
                idempotency_key=idempotency_key,
                request_hash=request_hash if idempotency_key else None,
            )
            event = await EventService.append(
                session,
                run_id=run.id,
                event_type=EventType.RUN_QUEUED,
                payload={"status": RunStatus.QUEUED.value},
            )
            events: list[RunEvent] = [event]
            scan = scan_for_injection(input_text)
            if scan.suspicious:
                GUARDRAIL_TRIGGERS_TOTAL.labels(type="user_input_injection").inc()
                events.append(
                    await EventService.append(
                        session,
                        run_id=run.id,
                        event_type=EventType.GUARDRAIL_TRIGGERED,
                        payload={
                            "type": "user_input_injection",
                            "signals": list(scan.signals),
                        },
                    )
                )
            await ConversationRepository.add_message(
                session, conversation_id=conversation_id, role="user", content=input_text
            )
            await session.commit()
        except IntegrityError:
            await session.rollback()
            if idempotency_key:
                existing = await RunRepository.get_by_idempotency(
                    session, api_key_id=api_key_id, idempotency_key=idempotency_key
                )
                if existing is not None and existing.request_hash == request_hash:
                    return existing
                raise Conflict(
                    "Idempotency-Key was reused with a different request body",
                    code="idempotency_conflict",
                ) from None
            raise
        await session.refresh(run)
        await EventService.publish(redis, run.id, events)
        await enqueuer.enqueue("execute_run", run.id)
        return run

    @staticmethod
    async def get_owned(session: AsyncSession, *, api_key: ApiKey, run_id: uuid.UUID) -> Run:
        run = await RunRepository.get_owned(session, api_key_id=api_key.id, run_id=run_id)
        if run is None:
            raise NotFound("Run not found")
        return run

    @staticmethod
    async def list_events(
        session: AsyncSession,
        *,
        api_key: ApiKey,
        run_id: uuid.UUID,
        after_seq: int,
        limit: int,
    ) -> tuple[list[RunEvent], int | None]:
        await RunService.get_owned(session, api_key=api_key, run_id=run_id)
        rows = await RunEventRepository.list_after(
            session, run_id=run_id, after_seq=after_seq, limit=limit
        )
        page = rows[:limit]
        next_after = page[-1].seq if len(rows) > limit and page else None
        return page, next_after

    @staticmethod
    async def cancel(
        session: AsyncSession,
        *,
        api_key: ApiKey,
        run_id: uuid.UUID,
        redis: Redis,
    ) -> Run:
        run = await RunRepository.get_owned_for_update(
            session, api_key_id=api_key.id, run_id=run_id
        )
        if run is None:
            raise NotFound("Run not found")
        status = RunStatus(run.status)
        if is_terminal(status):
            return run
        if run.cancel_requested:
            return run

        now = datetime.now(UTC)
        run.cancel_requested = True
        events: list[RunEvent] = []
        if status is RunStatus.WAITING_APPROVAL:
            assert_transition(status, RunStatus.CANCELLED)
            run.status = RunStatus.CANCELLED.value
            run.finished_at = now
            await ApprovalRepository.expire_for_run(session, run_id=run.id, now=now)
            events.append(
                await EventService.append(
                    session,
                    run_id=run.id,
                    event_type=EventType.RUN_CANCELLED,
                    payload={"reason": "cancelled_by_user"},
                )
            )
        else:
            events.append(
                await EventService.append(
                    session,
                    run_id=run.id,
                    event_type=EventType.RUN_CANCEL_REQUESTED,
                    payload={"status": status.value},
                )
            )
        await session.commit()
        await session.refresh(run)
        await EventService.publish(redis, run.id, events)
        return run
