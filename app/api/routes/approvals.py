"""Human approval listing and decisions."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request

from app.api.deps import ApiKeyDep, SessionDep
from app.schemas.approvals import (
    ApprovalDecision,
    ApprovalDecisionResult,
    ApprovalList,
    ApprovalOut,
)
from app.services.approvals import ApprovalService

router = APIRouter(prefix="/v1/approvals", tags=["approvals"])

ApprovalStatusFilter = Literal["pending", "approved", "rejected", "expired"]


@router.get("", response_model=ApprovalList)
async def list_approvals(
    session: SessionDep,
    api_key: ApiKeyDep,
    status: Annotated[ApprovalStatusFilter | None, Query()] = "pending",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> ApprovalList:
    approvals = await ApprovalService.list_owned(
        session, api_key=api_key, status=status, limit=limit
    )
    return ApprovalList(items=[ApprovalOut.model_validate(item) for item in approvals])


@router.get("/{approval_id}", response_model=ApprovalOut)
async def get_approval(
    approval_id: uuid.UUID, session: SessionDep, api_key: ApiKeyDep
) -> ApprovalOut:
    approval = await ApprovalService.get_owned(session, api_key=api_key, approval_id=approval_id)
    return ApprovalOut.model_validate(approval)


@router.post("/{approval_id}/decision", response_model=ApprovalDecisionResult)
async def decide_approval(
    approval_id: uuid.UUID,
    body: ApprovalDecision,
    request: Request,
    session: SessionDep,
    api_key: ApiKeyDep,
) -> ApprovalDecisionResult:
    approval, run, enqueued = await ApprovalService.decide(
        session,
        api_key=api_key,
        approval_id=approval_id,
        decision=body.decision,
        reason=body.reason,
        redis=request.app.state.redis,
        enqueuer=request.app.state.enqueuer,
    )
    return ApprovalDecisionResult(
        approval=ApprovalOut.model_validate(approval),
        run_status=run.status,
        enqueued=enqueued,
    )
