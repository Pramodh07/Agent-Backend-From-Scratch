"""Crash-resumable agent execution loop.

Execution is a pure function of what is already persisted:

* conversation messages give the user/assistant history;
* ``run_events`` replay the current run's assistant tool calls and tool results;
* ``tool_calls`` rows provide an execution ledger keyed by a deterministic hash,
  so a tool that already succeeded is never executed twice;
* the run row carries the state machine, budget and cancellation flag.

The executor holds a Postgres advisory lock for the duration of a run, takes
short transactions around each step, and commits before any network call.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agent.context import assemble_context, summarize_conversation
from app.agent.events import EventType
from app.agent.guardrails.output import FinalAnswer, FinalAnswerError, parse_final_answer
from app.agent.guardrails.tool_output import scan_for_injection
from app.agent.limits import advisory_lock, budget_exhausted, compute_cost, lock_key
from app.agent.llm.base import LLMClient, LLMError, LLMRequest
from app.agent.llm.retry import complete_with_retries
from app.agent.state import (
    ApprovalStatus,
    RunStatus,
    ToolCallStatus,
    assert_transition,
    can_transition,
    is_terminal,
)
from app.agent.tools.base import Tool, ToolContext, ToolResult, tool_call_key
from app.agent.tools.registry import ToolRegistry
from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import bind_log_context, get_logger, unbind_log_context
from app.core.metrics import (
    GUARDRAIL_TRIGGERS_TOTAL,
    observe_llm_failure,
    observe_llm_success,
    observe_run,
    observe_tool,
)
from app.core.redaction import redact_text
from app.core.tracing import get_tracer, set_span_attributes
from app.db.models.approval import Approval
from app.db.models.conversation import Conversation
from app.db.models.run import Run
from app.db.models.run_event import RunEvent
from app.db.models.tool_call import ToolCall
from app.db.session import SessionFactory
from app.repositories.approvals import ApprovalRepository
from app.repositories.conversations import ConversationRepository
from app.repositories.run_events import RunEventRepository
from app.repositories.runs import RunRepository
from app.repositories.tool_calls import ToolCallRepository
from app.services.events import EventService

_log = get_logger(__name__)


class RunFailure(Exception):
    """A controlled failure that transitions the run to ``failed``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class AgentExecutor:
    def __init__(
        self,
        *,
        settings: Settings,
        engine: AsyncEngine,
        session_factory: SessionFactory,
        redis: Redis,
        llm: LLMClient,
        tools: ToolRegistry,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings
        self._engine = engine
        self._session_factory = session_factory
        self._redis = redis
        self._llm = llm
        self._tools = tools
        self._clock = clock or (lambda: datetime.now(UTC))

    def _now(self) -> datetime:
        return self._clock()

    async def execute(self, run_id: uuid.UUID) -> None:
        bind_log_context(run_id=str(run_id))
        try:
            with get_tracer().start_as_current_span("agent.run") as span:
                set_span_attributes(span, run_id=str(run_id))
                try:
                    async with advisory_lock(self._engine, lock_key(run_id)) as acquired:
                        if not acquired:
                            _log.info("run.already_locked", run_id=str(run_id))
                            return
                        await self._execute_locked(run_id)
                except Exception as exc:
                    span.record_exception(exc)
                    span.set_status(Status(StatusCode.ERROR))
                    raise
        finally:
            unbind_log_context("run_id")

    # -- lifecycle ---------------------------------------------------------

    async def _execute_locked(self, run_id: uuid.UUID) -> None:
        async with self._session_factory() as session:
            run = await RunRepository.get(session, run_id)
            if run is None:
                _log.warning("run.missing", run_id=str(run_id))
                return
            status = RunStatus(run.status)
            if is_terminal(status):
                return

            if status is RunStatus.WAITING_APPROVAL:
                if await self._has_live_approval(session, run.id):
                    _log.info("run.still_waiting_approval", run_id=str(run.id))
                    return
                assert_transition(status, RunStatus.QUEUED)
                run.status = RunStatus.QUEUED.value
                await session.flush()
                status = RunStatus.QUEUED

            if status is RunStatus.QUEUED:
                resumed = run.started_at is not None
                if run.started_at is None:
                    run.started_at = self._now()
                assert_transition(RunStatus.QUEUED, RunStatus.RUNNING)
                run.status = RunStatus.RUNNING.value
                start_event = await EventService.append(
                    session,
                    run_id=run.id,
                    event_type=EventType.RUN_RESUMED if resumed else EventType.RUN_STARTED,
                    payload={"status": RunStatus.RUNNING.value},
                )
                await self._commit(session, run.id, [start_event])

            conversation = await session.get(Conversation, run.conversation_id)
            if conversation is None:
                await self._fail(
                    session,
                    run,
                    "conversation_missing",
                    "The conversation for this run no longer exists.",
                )
                return

            try:
                await self._loop(session, run, conversation)
            except RunFailure as failure:
                await self._fail(session, run, failure.code, failure.message)
            except Exception:
                _log.exception("run.crashed", run_id=str(run.id))
                await session.rollback()
                fresh = await RunRepository.get(session, run.id)
                if fresh is not None:
                    await self._fail(
                        session,
                        fresh,
                        "internal_error",
                        "The run failed because of an internal error.",
                    )

            if run.status == RunStatus.SUCCEEDED.value:
                await self._summarize_if_needed(session, run, conversation)

    async def _loop(
        self,
        session: AsyncSession,
        run: Run,
        conversation: Conversation,
    ) -> None:
        while True:
            await session.refresh(run)
            status = RunStatus(run.status)
            if is_terminal(status):
                return
            if run.cancel_requested:
                await self._cancel(session, run, "cancelled_by_user")
                return
            if self._wall_clock_exceeded(run):
                raise RunFailure(
                    "wall_clock_timeout",
                    "Run exceeded the "
                    f"{self._settings.run_wall_clock_timeout_s}s wall-clock limit.",
                )
            if budget_exhausted(run):
                raise RunFailure(
                    "token_budget_exceeded",
                    f"Run exhausted its token budget of {run.token_budget} tokens.",
                )

            pending = await ToolCallRepository.list_pending_for_run(session, run_id=run.id)
            if pending:
                paused = await self._process_tool_calls(session, run, pending)
                if paused:
                    return
                continue

            responses = await RunEventRepository.count_type(
                session, run_id=run.id, event_type=str(EventType.LLM_RESPONSE)
            )
            if responses >= run.max_steps:
                raise RunFailure(
                    "max_steps_exceeded",
                    f"Run reached the maximum of {run.max_steps} model steps.",
                )
            await self._llm_step(session, run, conversation, responses)

    def _wall_clock_exceeded(self, run: Run) -> bool:
        if run.started_at is None:
            return False
        elapsed = (self._now() - run.started_at).total_seconds()
        return elapsed > self._settings.run_wall_clock_timeout_s

    # -- model step --------------------------------------------------------

    async def _llm_step(
        self,
        session: AsyncSession,
        run: Run,
        conversation: Conversation,
        step_index: int,
    ) -> None:
        window = await assemble_context(
            session, run=run, conversation=conversation, settings=self._settings
        )
        request_event = await EventService.append(
            session,
            run_id=run.id,
            event_type=EventType.LLM_REQUEST,
            payload={
                "model": run.model,
                "step": step_index,
                "message_count": len(window.messages),
                "estimated_tokens": window.estimated_tokens,
            },
        )
        await self._commit(session, run.id, [request_event])
        request = LLMRequest(
            model=run.model,
            system=window.system,
            messages=window.messages,
            tools=self._tools.specs(),
            max_output_tokens=self._settings.llm_max_output_tokens,
        )
        with get_tracer().start_as_current_span("agent.llm") as span:
            set_span_attributes(
                span, model=run.model, step=step_index, provider=self._settings.llm_provider
            )
            try:
                response = await complete_with_retries(
                    self._llm,
                    request,
                    max_attempts=self._settings.llm_max_retries,
                    timeout_s=self._settings.llm_timeout_s,
                )
            except LLMError as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR))
                observe_llm_failure(run.model)
                raise RunFailure("llm_error", f"The language model call failed: {exc}") from exc

            price = self._settings.model_prices.get(
                response.model or run.model, self._settings.llm_price
            )
            cost = compute_cost(response.usage.input_tokens, response.usage.output_tokens, price)
            set_span_attributes(
                span,
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                cost_usd=float(cost),
                stop_reason=response.stop_reason or "",
            )

        prior_events = await RunEventRepository.list_all(session, run_id=run.id)
        final: FinalAnswer | None = None
        validation_error: str | None = None
        if not response.tool_calls:
            try:
                final = parse_final_answer(response.content)
            except FinalAnswerError as exc:
                validation_error = str(exc)
        response_event = await EventService.append(
            session,
            run_id=run.id,
            event_type=EventType.LLM_RESPONSE,
            payload={
                "model": response.model or run.model,
                "step": step_index,
                "content": response.content,
                "tool_calls": [
                    {
                        "id": call.id,
                        "name": call.name,
                        "arguments": call.arguments,
                    }
                    for call in response.tool_calls
                ],
                "usage": {
                    "input_tokens": response.usage.input_tokens,
                    "output_tokens": response.usage.output_tokens,
                },
                "stop_reason": response.stop_reason,
                "cost_usd": float(cost),
                "validation_error": validation_error,
            },
        )
        await RunRepository.add_usage(
            session,
            run,
            tokens_in=response.usage.input_tokens,
            tokens_out=response.usage.output_tokens,
            cost_usd=cost,
        )
        observe_llm_success(
            response.model or run.model,
            response.usage.input_tokens,
            response.usage.output_tokens,
            float(cost),
        )
        published: list[RunEvent] = [response_event]

        if budget_exhausted(run):
            await self._commit(session, run.id, published)
            raise RunFailure(
                "token_budget_exceeded",
                f"Run exhausted its token budget of {run.token_budget} tokens.",
            )

        if response.tool_calls:
            published.extend(
                await self._create_tool_calls(session, run, step_index, response_event)
            )
            await self._commit(session, run.id, published)
            return

        if final is not None:
            await self._succeed(session, run, conversation, final, published)
            return

        previous_failures = sum(
            1
            for event in prior_events
            if event.type == EventType.LLM_RESPONSE and event.payload.get("validation_error")
        )
        await self._commit(session, run.id, published)
        if previous_failures + 1 > self._settings.final_answer_retries:
            raise RunFailure(
                "final_answer_invalid",
                f"The model did not return a valid final answer: {validation_error}",
            )

    # -- tools -------------------------------------------------------------

    async def _create_tool_calls(
        self,
        session: AsyncSession,
        run: Run,
        step_index: int,
        response_event: RunEvent,
    ) -> list[RunEvent]:
        raw_calls = response_event.payload.get("tool_calls")
        if not isinstance(raw_calls, list):
            return []
        events: list[RunEvent] = []
        seen: set[str] = set()
        for item in raw_calls:
            if not isinstance(item, dict):
                continue
            call_id = str(item.get("id") or "")
            name = str(item.get("name") or "")
            if not name:
                continue
            arguments = item.get("arguments")
            parsed_arguments = arguments if isinstance(arguments, dict) else None
            key = tool_call_key(run.id, step_index, name, parsed_arguments)
            if key in seen:
                continue
            seen.add(key)
            if await ToolCallRepository.get_by_key(session, key) is not None:
                continue
            if parsed_arguments is None:
                message = "Tool arguments were not a valid JSON object."
                tool_call = await ToolCallRepository.create(
                    session,
                    run_id=run.id,
                    step_index=step_index,
                    tool_name=name,
                    arguments={},
                    idempotency_key=key,
                    status=ToolCallStatus.FAILED.value,
                )
                tool_call.error = message
                tool_call.result = {"content": message}
                events.append(
                    await EventService.append(
                        session,
                        run_id=run.id,
                        event_type=EventType.TOOL_FAILED,
                        payload={
                            "tool_call_id": str(tool_call.id),
                            "call_id": call_id,
                            "tool": name,
                            "step": step_index,
                            "reason": "invalid_arguments",
                            "content": message,
                        },
                    )
                )
                continue
            tool_call = await ToolCallRepository.create(
                session,
                run_id=run.id,
                step_index=step_index,
                tool_name=name,
                arguments=parsed_arguments,
                idempotency_key=key,
                status=ToolCallStatus.PENDING.value,
            )
            events.append(
                await EventService.append(
                    session,
                    run_id=run.id,
                    event_type=EventType.TOOL_REQUESTED,
                    payload={
                        "tool_call_id": str(tool_call.id),
                        "call_id": call_id,
                        "tool": name,
                        "step": step_index,
                        "arguments": parsed_arguments,
                    },
                )
            )
        return events

    def _resolve_call_ids(self, events: list[RunEvent], tool_call: ToolCall) -> list[str]:
        responses = [event for event in events if event.type == EventType.LLM_RESPONSE]
        if tool_call.step_index >= len(responses):
            return []
        raw_calls = responses[tool_call.step_index].payload.get("tool_calls")
        if not isinstance(raw_calls, list):
            return []
        call_ids: list[str] = []
        for item in raw_calls:
            if not isinstance(item, dict):
                continue
            arguments = item.get("arguments")
            key = tool_call_key(
                tool_call.run_id,
                tool_call.step_index,
                str(item.get("name") or ""),
                arguments if isinstance(arguments, dict) else None,
            )
            if key == tool_call.idempotency_key:
                call_id = str(item.get("id") or "")
                if call_id:
                    call_ids.append(call_id)
        return call_ids or [str(tool_call.id)]

    async def _process_tool_calls(
        self, session: AsyncSession, run: Run, pending: list[ToolCall]
    ) -> bool:
        events = await RunEventRepository.list_all(session, run_id=run.id)
        for tool_call in pending:
            call_ids = self._resolve_call_ids(events, tool_call)
            status = ToolCallStatus(tool_call.status)

            if status is ToolCallStatus.REJECTED:
                await self._finish_tool_failure(
                    session,
                    tool_call,
                    call_ids,
                    "rejected_by_reviewer",
                    "The human reviewer rejected this tool call.",
                )
                continue

            approval = await ApprovalRepository.get_for_tool_call(
                session, tool_call_id=tool_call.id
            )
            if status in (ToolCallStatus.AWAITING_APPROVAL, ToolCallStatus.APPROVED):
                paused, approval = await self._check_approval(session, run, tool_call, approval)
                if paused:
                    return True
                if approval is None or approval.status != ApprovalStatus.APPROVED.value:
                    continue

            if tool_call.status == ToolCallStatus.PENDING.value:
                tool = self._tools.get(tool_call.tool_name)
                if tool is None:
                    await self._finish_tool_failure(
                        session,
                        tool_call,
                        call_ids,
                        "unknown_tool",
                        f"Unknown tool: {tool_call.tool_name}",
                    )
                    if await self._unknown_tool_failures(session, run.id) > (
                        self._settings.unknown_tool_error_limit
                    ):
                        raise RunFailure(
                            "unknown_tool_limit",
                            "The model repeatedly requested tools that do not exist.",
                        )
                    continue
                if tool.risk == "write":
                    paused, approval = await self._check_approval(session, run, tool_call, approval)
                    if paused:
                        return True
                    if approval is None or approval.status != ApprovalStatus.APPROVED.value:
                        continue

            await self._execute_tool(session, run, tool_call, call_ids)
        return False

    async def _check_approval(
        self,
        session: AsyncSession,
        run: Run,
        tool_call: ToolCall,
        approval: Approval | None,
    ) -> tuple[bool, Approval | None]:
        now = self._now()
        if approval is None:
            approval = await ApprovalRepository.create(
                session,
                run_id=run.id,
                tool_call_id=tool_call.id,
                expires_at=now + timedelta(hours=self._settings.approval_ttl_hours),
            )
            created = True
        else:
            created = False

        if approval.status == ApprovalStatus.PENDING.value:
            if approval.expires_at <= now:
                approval.status = ApprovalStatus.EXPIRED.value
                approval.decided_at = now
                await session.flush()
                raise RunFailure(
                    "approval_expired",
                    "The approval request expired before a human decision.",
                )
            tool_call.status = ToolCallStatus.AWAITING_APPROVAL.value
            events: list[RunEvent] = []
            if created:
                events.append(
                    await EventService.append(
                        session,
                        run_id=run.id,
                        event_type=EventType.APPROVAL_REQUIRED,
                        payload={
                            "approval_id": str(approval.id),
                            "tool_call_id": str(tool_call.id),
                            "tool": tool_call.tool_name,
                            "step": tool_call.step_index,
                            "expires_at": approval.expires_at.isoformat(),
                        },
                    )
                )
            if run.status != RunStatus.WAITING_APPROVAL.value:
                assert_transition(RunStatus(run.status), RunStatus.WAITING_APPROVAL)
                run.status = RunStatus.WAITING_APPROVAL.value
                events.append(
                    await EventService.append(
                        session,
                        run_id=run.id,
                        event_type=EventType.RUN_WAITING_APPROVAL,
                        payload={"tool_call_id": str(tool_call.id)},
                    )
                )
            await self._commit(session, run.id, events)
            return True, approval

        if approval.status == ApprovalStatus.REJECTED.value:
            await self._finish_tool_failure(
                session,
                tool_call,
                self._resolve_call_ids(
                    await RunEventRepository.list_all(session, run_id=run.id), tool_call
                ),
                "rejected_by_reviewer",
                "The human reviewer rejected this tool call.",
            )
            return False, approval
        if approval.status == ApprovalStatus.EXPIRED.value:
            raise RunFailure(
                "approval_expired", "The approval request expired before a human decision."
            )
        return False, approval

    async def _unknown_tool_failures(self, session: AsyncSession, run_id: uuid.UUID) -> int:
        events = await RunEventRepository.list_all(session, run_id=run_id)
        return sum(
            1
            for event in events
            if event.type == EventType.TOOL_FAILED and event.payload.get("reason") == "unknown_tool"
        )

    async def _execute_tool(
        self,
        session: AsyncSession,
        run: Run,
        tool_call: ToolCall,
        call_ids: list[str],
    ) -> None:
        tool = self._tools.get(tool_call.tool_name)
        if tool is None:
            await self._finish_tool_failure(
                session,
                tool_call,
                call_ids,
                "unknown_tool",
                f"Unknown tool: {tool_call.tool_name}",
            )
            return

        now = self._now()
        tool_call.status = ToolCallStatus.RUNNING.value
        tool_call.started_at = now
        started_event = await EventService.append(
            session,
            run_id=run.id,
            event_type=EventType.TOOL_STARTED,
            payload={
                "tool_call_id": str(tool_call.id),
                "call_ids": call_ids,
                "tool": tool_call.tool_name,
                "step": tool_call.step_index,
            },
        )
        await self._commit(session, run.id, [started_event])

        context = ToolContext(
            run_id=run.id,
            tool_call_id=tool_call.id,
            conversation_id=run.conversation_id,
            api_key_id=run.api_key_id,
            step_index=tool_call.step_index,
            llm_call_id=call_ids[0] if call_ids else str(tool_call.id),
        )
        with get_tracer().start_as_current_span("agent.tool") as span:
            set_span_attributes(
                span, tool=tool_call.tool_name, step=tool_call.step_index, risk=tool.risk
            )
            started = time.perf_counter()
            result = await self._run_tool(tool, dict(tool_call.arguments), context)
            duration_s = time.perf_counter() - started
            set_span_attributes(span, ok=result.ok, duration_ms=int(duration_s * 1000))
        duration_ms = int(duration_s * 1000)
        finished_at = self._now()

        tool_call.finished_at = finished_at
        tool_call.duration_ms = duration_ms
        content = self._truncate_output(result.content)
        tool_call.result = self._json_safe({"content": content, "data": result.data})
        events: list[RunEvent] = []
        scan = scan_for_injection(content)
        if scan.suspicious:
            GUARDRAIL_TRIGGERS_TOTAL.labels(type="tool_output_injection").inc()
            events.append(
                await EventService.append(
                    session,
                    run_id=run.id,
                    event_type=EventType.GUARDRAIL_TRIGGERED,
                    payload={
                        "type": "tool_output_injection",
                        "tool": tool_call.tool_name,
                        "tool_call_id": str(tool_call.id),
                        "step": tool_call.step_index,
                        "signals": list(scan.signals),
                    },
                )
            )
        if result.ok:
            tool_call.status = ToolCallStatus.SUCCEEDED.value
            tool_call.error = None
            event_type = EventType.TOOL_SUCCEEDED
            status_label = "succeeded"
        else:
            tool_call.status = ToolCallStatus.FAILED.value
            tool_call.error = content
            event_type = EventType.TOOL_FAILED
            status_label = "failed"

        for call_id in call_ids:
            events.append(
                await EventService.append(
                    session,
                    run_id=run.id,
                    event_type=event_type,
                    payload={
                        "tool_call_id": str(tool_call.id),
                        "call_id": call_id,
                        "tool": tool_call.tool_name,
                        "step": tool_call.step_index,
                        "content": content,
                        "duration_ms": duration_ms,
                    },
                )
            )
        await self._commit(session, run.id, events)
        observe_tool(tool_call.tool_name, status_label, duration_s)

    async def _run_tool(
        self, tool: Tool, arguments: dict[str, Any], context: ToolContext
    ) -> ToolResult:
        try:
            return await asyncio.wait_for(
                tool.run(arguments, context), timeout=self._settings.tool_timeout_s
            )
        except TimeoutError:
            return ToolResult.failure(
                f"Tool timed out after {self._settings.tool_timeout_s} seconds."
            )
        except AppError as exc:
            return ToolResult.failure(exc.message)
        except Exception as exc:
            return ToolResult.failure(f"Tool raised {type(exc).__name__}: {exc}")

    async def _finish_tool_failure(
        self,
        session: AsyncSession,
        tool_call: ToolCall,
        call_ids: list[str],
        reason: str,
        message: str,
    ) -> None:
        content = self._truncate_output(message)
        tool_call.status = ToolCallStatus.FAILED.value
        tool_call.error = content
        tool_call.result = {"content": content}
        tool_call.finished_at = self._now()
        events: list[RunEvent] = []
        for call_id in call_ids:
            events.append(
                await EventService.append(
                    session,
                    run_id=tool_call.run_id,
                    event_type=EventType.TOOL_FAILED,
                    payload={
                        "tool_call_id": str(tool_call.id),
                        "call_id": call_id,
                        "tool": tool_call.tool_name,
                        "step": tool_call.step_index,
                        "reason": reason,
                        "content": content,
                    },
                )
            )
        await self._commit(session, tool_call.run_id, events)

    # -- terminal transitions ---------------------------------------------

    async def _succeed(
        self,
        session: AsyncSession,
        run: Run,
        conversation: Conversation,
        final: FinalAnswer,
        published: list[RunEvent],
    ) -> None:
        status = RunStatus(run.status)
        assert_transition(status, RunStatus.SUCCEEDED)
        now = self._now()
        run.status = RunStatus.SUCCEEDED.value
        run.result = final.model_dump()
        run.error = None
        run.finished_at = now
        await ConversationRepository.add_message(
            session,
            conversation_id=run.conversation_id,
            role="assistant",
            content=final.answer,
        )
        published.append(
            await EventService.append(
                session,
                run_id=run.id,
                event_type=EventType.RUN_SUCCEEDED,
                payload={
                    "answer": final.answer,
                    "sources": final.sources,
                    "confidence": final.confidence,
                },
            )
        )
        await self._commit(session, run.id, published)
        self._observe_terminal(run, RunStatus.SUCCEEDED)

    async def _fail(
        self,
        session: AsyncSession,
        run: Run,
        code: str,
        message: str,
    ) -> None:
        status = RunStatus(run.status)
        if is_terminal(status):
            return
        now = self._now()
        if status is RunStatus.QUEUED:
            assert_transition(RunStatus.QUEUED, RunStatus.RUNNING)
            run.status = RunStatus.RUNNING.value
            status = RunStatus.RUNNING
        if status is RunStatus.WAITING_APPROVAL:
            await ApprovalRepository.expire_for_run(session, run_id=run.id, now=now)
        if can_transition(status, RunStatus.FAILED):
            run.status = RunStatus.FAILED.value
        run.error = redact_text(message)
        run.finished_at = now
        event = await EventService.append(
            session,
            run_id=run.id,
            event_type=EventType.RUN_FAILED,
            payload={"error": code, "message": run.error},
        )
        await self._commit(session, run.id, [event])
        self._observe_terminal(run, RunStatus.FAILED)

    async def _cancel(self, session: AsyncSession, run: Run, reason: str) -> None:
        status = RunStatus(run.status)
        if is_terminal(status):
            return
        now = self._now()
        if status is RunStatus.WAITING_APPROVAL:
            await ApprovalRepository.expire_for_run(session, run_id=run.id, now=now)
        assert_transition(status, RunStatus.CANCELLED)
        run.status = RunStatus.CANCELLED.value
        run.finished_at = now
        event = await EventService.append(
            session,
            run_id=run.id,
            event_type=EventType.RUN_CANCELLED,
            payload={"reason": reason},
        )
        await self._commit(session, run.id, [event])
        self._observe_terminal(run, RunStatus.CANCELLED)

    def _observe_terminal(self, run: Run, status: RunStatus) -> None:
        duration_s = 0.0
        if run.started_at is not None and run.finished_at is not None:
            duration_s = (run.finished_at - run.started_at).total_seconds()
        observe_run(status.value, duration_s)
        span = trace.get_current_span()
        if span.is_recording():
            set_span_attributes(span, run_status=status.value, run_duration_s=duration_s)

    # -- helpers -----------------------------------------------------------

    async def _has_live_approval(self, session: AsyncSession, run_id: uuid.UUID) -> bool:
        now = self._now()
        approvals = await ApprovalRepository.list_for_run(session, run_id=run_id)
        return any(
            approval.status == ApprovalStatus.PENDING.value and approval.expires_at > now
            for approval in approvals
        )

    async def _summarize_if_needed(
        self, session: AsyncSession, run: Run, conversation: Conversation
    ) -> None:
        try:
            summary = await summarize_conversation(
                session, conversation=conversation, llm=self._llm, settings=self._settings
            )
            if summary is None:
                return
            event = await EventService.append(
                session,
                run_id=run.id,
                event_type=EventType.CONVERSATION_SUMMARIZED,
                payload={"summary_chars": len(summary)},
            )
            await self._commit(session, run.id, [event])
        except Exception:  # pragma: no cover - summarisation must never fail a run
            _log.exception("conversation.summary_failed", run_id=str(run.id))
            await session.rollback()

    async def _commit(
        self, session: AsyncSession, run_id: uuid.UUID, events: list[RunEvent]
    ) -> None:
        await session.commit()
        if not events:
            return
        try:
            await EventService.publish(self._redis, run_id, events)
        except Exception:  # pragma: no cover - live fan-out is best effort
            _log.warning("event.publish_failed", run_id=str(run_id))

    def _truncate_output(self, content: str) -> str:
        limit = self._settings.max_tool_output_bytes
        encoded = content.encode("utf-8")
        if len(encoded) <= limit:
            return content
        return encoded[:limit].decode("utf-8", "ignore") + "\n...[truncated]"

    @staticmethod
    def _json_safe(value: Any) -> Any:
        try:
            return json.loads(json.dumps(value, default=str))
        except (TypeError, ValueError):
            return {"content": str(value)}


__all__ = ["AgentExecutor", "RunFailure"]
