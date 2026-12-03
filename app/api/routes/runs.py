"""Run inspection, event replay and cancellation endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse

from app.agent.state import RunStatus, is_terminal
from app.api.deps import ApiKeyDep, SessionDep
from app.schemas.runs import CancelResult, RunEventOut, RunEventPage, RunOut
from app.services.runs import RunService
from app.services.stream import StreamService, parse_last_event_id

router = APIRouter(prefix="/v1/runs", tags=["runs"])


@router.get("/{run_id}", response_model=RunOut)
async def get_run(run_id: uuid.UUID, session: SessionDep, api_key: ApiKeyDep) -> RunOut:
    run = await RunService.get_owned(session, api_key=api_key, run_id=run_id)
    return RunOut.model_validate(run)


@router.get("/{run_id}/stream")
async def stream_run(
    run_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    api_key: ApiKeyDep,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    run = await RunService.get_owned(session, api_key=api_key, run_id=run_id)
    after_seq = parse_last_event_id(last_event_id)
    settings = request.app.state.settings
    stream = StreamService.stream(
        redis=request.app.state.redis,
        session_factory=request.app.state.session_factory,
        run_id=run.id,
        after_seq=after_seq,
        keepalive_s=settings.sse_keepalive_seconds,
        terminal_at_start=is_terminal(RunStatus(run.status)),
    )
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{run_id}/events", response_model=RunEventPage)
async def list_events(
    run_id: uuid.UUID,
    session: SessionDep,
    api_key: ApiKeyDep,
    after_seq: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> RunEventPage:
    events, next_after = await RunService.list_events(
        session,
        api_key=api_key,
        run_id=run_id,
        after_seq=after_seq,
        limit=limit,
    )
    return RunEventPage(
        items=[RunEventOut.model_validate(event) for event in events],
        next_after_seq=next_after,
    )


@router.post("/{run_id}/cancel", response_model=CancelResult)
async def cancel_run(
    run_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    api_key: ApiKeyDep,
) -> CancelResult:
    run = await RunService.cancel(
        session,
        api_key=api_key,
        run_id=run_id,
        redis=request.app.state.redis,
    )
    return CancelResult(run_id=run.id, status=run.status, cancel_requested=run.cancel_requested)
