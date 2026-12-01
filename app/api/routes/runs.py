"""Run inspection, event replay and cancellation endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.api.deps import ApiKeyDep, SessionDep
from app.schemas.runs import CancelResult, RunEventOut, RunEventPage, RunOut
from app.services.runs import RunService

router = APIRouter(prefix="/v1/runs", tags=["runs"])


@router.get("/{run_id}", response_model=RunOut)
async def get_run(run_id: uuid.UUID, session: SessionDep, api_key: ApiKeyDep) -> RunOut:
    run = await RunService.get_owned(session, api_key=api_key, run_id=run_id)
    return RunOut.model_validate(run)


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
