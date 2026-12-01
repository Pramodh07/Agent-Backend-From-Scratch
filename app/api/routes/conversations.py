"""Conversation and run submission endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, status

from app.api.deps import ApiKeyDep, SessionDep
from app.schemas.conversations import (
    ConversationCreate,
    ConversationDetail,
    ConversationList,
    ConversationOut,
    MessageOut,
)
from app.schemas.runs import RunCreate, RunCreated
from app.services.conversations import ConversationService
from app.services.runs import RunService

router = APIRouter(prefix="/v1", tags=["conversations"])


@router.post(
    "/conversations",
    response_model=ConversationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_conversation(
    body: ConversationCreate,
    session: SessionDep,
    api_key: ApiKeyDep,
) -> ConversationOut:
    conversation = await ConversationService.create(session, api_key=api_key, title=body.title)
    return ConversationOut.model_validate(conversation)


@router.get("/conversations", response_model=ConversationList)
async def list_conversations(
    session: SessionDep,
    api_key: ApiKeyDep,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ConversationList:
    rows, next_cursor = await ConversationService.list_page(
        session, api_key=api_key, cursor=cursor, limit=limit
    )
    return ConversationList(
        items=[ConversationOut.model_validate(row) for row in rows],
        next_cursor=next_cursor,
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: uuid.UUID,
    session: SessionDep,
    api_key: ApiKeyDep,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> ConversationDetail:
    conversation, messages, next_cursor = await ConversationService.get_detail(
        session,
        api_key=api_key,
        conversation_id=conversation_id,
        cursor=cursor,
        limit=limit,
    )
    return ConversationDetail(
        id=conversation.id,
        title=conversation.title,
        summary=conversation.summary,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        messages=[MessageOut.model_validate(message) for message in messages],
        next_cursor=next_cursor,
    )


@router.post(
    "/conversations/{conversation_id}/runs",
    response_model=RunCreated,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_run(
    conversation_id: uuid.UUID,
    body: RunCreate,
    request: Request,
    session: SessionDep,
    api_key: ApiKeyDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> RunCreated:
    run = await RunService.create(
        session,
        api_key=api_key,
        conversation_id=conversation_id,
        body=body,
        idempotency_key=idempotency_key,
        settings=request.app.state.settings,
        redis=request.app.state.redis,
        enqueuer=request.app.state.enqueuer,
    )
    return RunCreated(run_id=run.id, status=run.status)
